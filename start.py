"""Запуск игры двойным кликом через start-windows.bat или start-mac.command."""

import argparse
import platform
import re
import socket
import subprocess
import webbrowser
from ipaddress import IPv4Address

from server import GameServer
from online import run_online


def local_addresses() -> list[str]:
    addresses = []
    preferred = None
    try:
        if platform.system() == "Darwin":
            # Имя Mac не всегда разрешается в IPv4. Интерфейсы en* включают Wi-Fi и Ethernet.
            interfaces = subprocess.check_output(["/sbin/ifconfig", "-a"], text=True, timeout=3)
            for block in re.split(r"(?m)(?=^\w+:)", interfaces):
                if block.startswith("en"):
                    addresses.extend(re.findall(r"(?m)^\s+inet (\d+\.\d+\.\d+\.\d+) ", block))
        else:
            # UDP connect определяет интерфейс по умолчанию без отправки пакетов.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
                connection.settimeout(1)
                try:
                    connection.connect(("192.0.2.1", 80))
                    preferred = connection.getsockname()[0]
                except OSError:
                    pass
            addresses.extend(info[4][0] for info in socket.getaddrinfo(
                socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM
            ))
    except (OSError, subprocess.SubprocessError):
        pass
    if preferred:
        addresses.append(preferred)

    usable = [address for address in map(IPv4Address, dict.fromkeys(addresses))
              if not (address.is_loopback or address.is_unspecified)]
    usable.sort(key=lambda address: (not address.is_private, address.is_link_local, str(address) != preferred))
    return [str(address) for address in usable]


def choose_mode() -> str:
    modes = {"": "local", "1": "local", "2": "lan", "3": "online"}
    print("1. Играть за одним компьютером\n2. Играть по локальной сети\n3. Играть через интернет")
    while (choice := input("Выбери 1, 2 или 3 [1]: ").strip()) not in modes:
        print("Введи 1, 2 или 3.")
    return modes[choice]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("local", "lan", "online"))
    parser.add_argument("--no-browser", action="store_true")
    arguments = parser.parse_args()
    mode = arguments.mode or choose_mode()
    if mode == "online":
        run_online(open_browser=not arguments.no_browser)
        return

    network = mode == "lan"
    with GameServer(("0.0.0.0" if network else "127.0.0.1", 0)) as server:
        local = f"http://127.0.0.1:{server.server_port}/"
        print(f"Игра запущена: {local}", flush=True)
        addresses = [f"http://{ip}:{server.server_port}/" for ip in local_addresses()] if network else []
        if network:
            for address in addresses:
                print(f"Адрес в локальной сети: {address}", flush=True)
            if not addresses:
                print(f"Найди свой IPv4 в настройках Wi-Fi. Порт игры: {server.server_port}.", flush=True)
        print("Оставь это окно открытым во время игры.", flush=True)
        if not arguments.no_browser:
            webbrowser.open(addresses[0] if addresses else local)
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        pass
    except (OSError, RuntimeError) as error:
        raise SystemExit(str(error)) from error
