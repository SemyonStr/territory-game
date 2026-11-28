"""Временная ссылка для игры через интернет."""

import argparse
import hashlib
import platform
import re
import secrets
import shutil
import subprocess
import tarfile
import webbrowser
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode
from urllib.request import urlopen

from server import GameServer


VERSION = "2026.11.2"
RELEASE = f"https://github.com/cloudflare/cloudflared/releases/download/{VERSION}"
# SHA-256 опубликованных файлов из GitHub Releases API.
CHECKSUMS = {
    "cloudflared-darwin-amd64.tgz": "6153d9ec629174882a3adbff2f7dc5a24b4f3bdd7ccc38eaa84fba26eb890311",
    "cloudflared-darwin-arm64.tgz": "f6d58eeec91ad1ec5fd1f7e4a587303772929b2625be5d24068033851c36ff55",
    "cloudflared-windows-amd64.exe": "555b46c85582461d189cac30d14ad05480d612613801be9f110b8ce08c5b2113",
    "cloudflared-windows-386.exe": "272154d4b8a83a2a9bd55502ab27e721838c42772396751eb5a5fc4739c9f23a",
}
TOOLS_DIRECTORY = Path(__file__).resolve().parent / ".tools"
TUNNEL_ADDRESS = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com(?=\s|\||$)")


def release_asset(system: str, machine: str) -> str | None:
    machine = machine.lower()
    is_x64 = machine in {"amd64", "x86_64"}
    is_arm64 = machine in {"arm64", "aarch64"}
    if system == "Windows":
        # Cloudflare выпускает x64; Windows 11 на ARM запускает его через эмуляцию.
        if is_x64 or is_arm64:
            return "cloudflared-windows-amd64.exe"
        if machine in {"x86", "i386", "i686"}:
            return "cloudflared-windows-386.exe"
    if system == "Darwin":
        if is_arm64:
            return "cloudflared-darwin-arm64.tgz"
        if is_x64:
            return "cloudflared-darwin-amd64.tgz"
    return None


def download_cloudflared(asset: str, cache: Path, executable: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=cache) as directory:
        staging = Path(directory)
        download = staging / asset
        url = f"{RELEASE}/{asset}"
        if asset.endswith(".tgz"):
            # Системный curl использует хранилище доверенных сертификатов macOS.
            subprocess.run(
                ["/usr/bin/curl", "--fail", "--location", "--silent", "--show-error",
                 "--connect-timeout", "15", "--max-time", "90", "--output", str(download), url],
                check=True,
            )
        else:
            with urlopen(url, timeout=30) as response, download.open("wb") as output:
                shutil.copyfileobj(response, output)
        if hashlib.sha256(download.read_bytes()).hexdigest() != CHECKSUMS[asset]:
            raise RuntimeError("Контрольная сумма cloudflared не совпала.")
        program = download
        if asset.endswith(".tgz"):
            program = staging / executable.name
            with tarfile.open(download, "r:gz") as archive:
                member = next((item for item in archive if item.name in {"cloudflared", "./cloudflared"}), None)
                if member is None or not member.isfile():
                    raise RuntimeError("В архиве cloudflared отсутствует исполняемый файл.")
                with archive.extractfile(member) as source, program.open("wb") as output:
                    shutil.copyfileobj(source, output)
            program.chmod(0o755)
        try:
            program.replace(executable)
        except PermissionError:
            # На Windows второй запуск может уже использовать тот же файл.
            if not executable.is_file():
                raise


def cloudflared_path() -> str:
    installed = shutil.which("cloudflared")
    if installed:
        return installed
    asset = release_asset(platform.system(), platform.machine())
    if asset is None:
        raise RuntimeError("Для этой системы установи cloudflared вручную. См. README.md.")

    cache = TOOLS_DIRECTORY / VERSION / asset
    executable = cache / ("cloudflared.exe" if asset.endswith(".exe") else "cloudflared")
    if not executable.is_file():
        print("Первый запуск через интернет. Загружаю cloudflared…", flush=True)
        try:
            download_cloudflared(asset, cache, executable)
        except (OSError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as error:
            raise RuntimeError(f"Не удалось подготовить cloudflared. Проверь доступ к GitHub. {error}") from error
    return str(executable)


def read_address(tunnel: subprocess.Popen[str], results: Queue[str | None]) -> None:
    if tunnel.stdout is None:
        return
    address = None
    for line in tunnel.stdout:
        match = TUNNEL_ADDRESS.search(line)
        if match:
            address = match.group()
        if address and "Registered tunnel connection" in line:
            results.put(address)
            break
    else:
        results.put(None)
        return
    # Продолжаем читать журнал, чтобы труба вывода процесса не заполнилась.
    for _ in tunnel.stdout:
        pass


def stop_tunnel(tunnel: subprocess.Popen[str]) -> None:
    if tunnel.poll() is None:
        tunnel.terminate()
        try:
            tunnel.wait(timeout=5)
        except subprocess.TimeoutExpired:
            tunnel.kill()
            tunnel.wait()


def run_online(open_browser: bool = True) -> None:
    binary = cloudflared_path()
    key = secrets.token_urlsafe(24)
    with GameServer(("127.0.0.1", 0), access_key=key) as server, TemporaryDirectory() as directory:
        origin = f"http://127.0.0.1:{server.server_port}"
        config = Path(directory) / "tunnel.yml"
        config.write_text("{}\n", encoding="utf-8")
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with subprocess.Popen(
                [binary, "tunnel", "--config", str(config), "--no-autoupdate",
                 "--protocol", "http2", "--url", origin],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
            ) as tunnel:
                try:
                    results: Queue[str | None] = Queue()
                    Thread(target=read_address, args=(tunnel, results), daemon=True).start()
                    print("Создаю ссылку через интернет…", flush=True)
                    address = results.get(timeout=60)
                    if not address:
                        raise RuntimeError("Cloudflare завершился до подключения. Проверь доступ к интернету.")
                    invite = f"{address}/?{urlencode({'key': key})}"
                    print(f"Ссылка для всех игроков: {invite}", flush=True)
                    print("Оставь это окно открытым во время игры.", flush=True)
                    if open_browser:
                        webbrowser.open(invite)
                    if tunnel.wait() != 0:
                        raise RuntimeError("Связь с Cloudflare прервалась.")
                except Empty as error:
                    raise RuntimeError("Cloudflare не подключился за 60 секунд. Проверь доступ к интернету и порту TCP 7844.") from error
                finally:
                    stop_tunnel(tunnel)
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true")
    arguments = parser.parse_args()
    try:
        run_online(open_browser=not arguments.no_browser)
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as error:
        raise SystemExit(str(error)) from error
