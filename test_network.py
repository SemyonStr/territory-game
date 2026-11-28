import json
import os
import platform
import re
import signal
import subprocess
import sys
import unittest
from contextlib import contextmanager
from http.cookiejar import CookieJar
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

from online import cloudflared_path, release_asset
from server import GameServer


ROOT = Path(__file__).resolve().parent


def request(client, url, body=None, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    return client.open(Request(url, data, headers), timeout=8)


def api(client, origin, route, body=None, token=None):
    with request(client, urljoin(origin, f"/api/rooms{route}"), body, token) as response:
        return json.load(response)


@contextmanager
def launch(mode):
    if os.name == "nt":
        command = [os.environ["COMSPEC"], "/d", "/c", "start-windows.bat"]
    else:
        command = ["/bin/bash", "./start-mac.command"]
    env = dict(os.environ)
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    with TemporaryDirectory() as folder:
        env["TERRITORY_HISTORY_PATH"] = str(Path(folder) / "history.sqlite3")
        with subprocess.Popen(
            [*command, "--mode", mode, "--no-browser"], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", start_new_session=os.name != "nt",
        ) as process:
            lines = Queue()

            def read_output():
                for line in process.stdout:
                    lines.put(line.strip())
                lines.put(None)

            reader = Thread(target=read_output, daemon=True)
            reader.start()
            try:
                yield lines
            finally:
                if process.poll() is None:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                    else:
                        os.killpg(process.pid, signal.SIGINT)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                reader.join(timeout=3)


def wait_for_url(lines, pattern, timeout=15):
    deadline = monotonic() + timeout
    diagnostics = []
    try:
        while (remaining := deadline - monotonic()) > 0:
            line = lines.get(timeout=remaining)
            if line is None:
                break
            match = re.search(pattern, line)
            if match:
                return match.group()
            diagnostics.append(line)
    except Empty:
        pass
    raise AssertionError("В окне запуска появился неожиданный вывод:\n" + "\n".join(diagnostics))


class NetworkTest(unittest.TestCase):
    def test_server_binds_without_reverse_dns(self):
        with patch("socket.getfqdn", side_effect=AssertionError("reverse DNS")), GameServer(("0.0.0.0", 0)) as server:
            self.assertGreater(server.server_port, 0)

    def game_between_two_clients(self, host, guest, origin, first, second):
        room = "/" + first["id"]
        self.assertNotEqual(first["seat"], second["seat"])
        self.assertNotEqual(first["token"], second["token"])
        self.assertEqual(second["names"], {first["seat"]: "Ведущий", second["seat"]: "Гость"})
        self.assertFalse(api(host, origin, room, token=first["token"])["waiting"])
        self.assertEqual(api(guest, origin, "")["rooms"], [])
        with self.assertRaises(HTTPError) as full:
            api(guest, origin, room + "/join", {})
        self.assertEqual(full.exception.code, 409)

        black_client, black = (host, first) if first["seat"] == "B" else (guest, second)
        red_client, red = (guest, second) if first["seat"] == "B" else (host, first)
        click = {"action": "click", "x": 1, "y": 2}
        api(black_client, origin, room + "/action", click, black["token"])
        api(black_client, origin, room + "/action", click, black["token"])
        red_state = api(red_client, origin, room, token=red["token"])
        self.assertEqual(red_state["game"]["turn"], "R")
        self.assertEqual(red_state["game"]["points"], [[1, 2, "B"]])
        api(red_client, origin, room + "/action", {"action": "offer"}, red["token"])
        api(black_client, origin, room + "/action", {"action": "accept"}, black["token"])
        self.assertTrue(api(host, origin, room, token=first["token"])["game"]["finished"])
        self.assertTrue(api(guest, origin, room, token=second["token"])["game"]["finished"])

    def test_lan_launcher_and_two_players(self):
        with launch("lan") as lines:
            origin = wait_for_url(lines, r"http://127\.0\.0\.1:\d+/")
            host, guest = build_opener(), build_opener()
            first = api(host, origin, "", {"size": 4, "mode": "network", "player_name": "Ведущий"})
            self.assertEqual(api(guest, origin, "")["rooms"][0]["id"], first["id"])
            invite = urljoin(origin, first["invite"])
            with request(guest, invite) as response:
                self.assertEqual(parse_qs(urlsplit(response.url).query), {"room": [first["id"]]})
                self.assertIn(b'id="join-invite"', response.read())
            second = api(guest, invite, f"/{first['id']}/join", {"player_name": "Гость"})
            self.game_between_two_clients(host, guest, origin, first, second)

    def test_music_supports_browser_range_requests(self):
        with launch("local") as lines:
            origin = wait_for_url(lines, r"http://127\.0\.0\.1:\d+/")
            url = urljoin(origin, "BandLabSong.mp3")
            original = (ROOT / "web" / "BandLabSong.mp3").read_bytes()
            with build_opener().open(Request(url, headers={"Range": "bytes=0-31"}), timeout=5) as part:
                self.assertEqual(part.status, 206)
                self.assertEqual(part.headers["Content-Type"], "audio/mpeg")
                self.assertEqual(part.headers["Content-Range"], f"bytes 0-31/{len(original)}")
                self.assertEqual(part.read(), original[:32])
            with self.assertRaises(HTTPError) as bad_range:
                build_opener().open(Request(url, headers={"Range": "bytes=-0"}), timeout=5)
            with bad_range.exception as error:
                self.assertEqual(error.code, 416)
                self.assertEqual(error.headers["Content-Range"], f"bytes */{len(original)}")

    def test_cloudflared_assets_for_supported_os(self):
        self.assertEqual(release_asset("Windows", "AMD64"), "cloudflared-windows-amd64.exe")
        self.assertEqual(release_asset("Windows", "ARM64"), "cloudflared-windows-amd64.exe")
        self.assertEqual(release_asset("Windows", "x86"), "cloudflared-windows-386.exe")
        self.assertEqual(release_asset("Darwin", "arm64"), "cloudflared-darwin-arm64.tgz")
        self.assertEqual(release_asset("Darwin", "x86_64"), "cloudflared-darwin-amd64.tgz")

    @unittest.skipUnless(os.environ.get("TERRITORY_TEST_DOWNLOAD") == "1", "requires GitHub access")
    def test_download_cloudflared_and_run_binary(self):
        binary = cloudflared_path()
        output = subprocess.check_output([binary, "--version"], text=True, timeout=10)
        self.assertIn("cloudflared version", output)
        if platform.system() == "Windows":
            self.assertTrue(binary.lower().endswith(".exe"))

    @unittest.skipUnless(os.environ.get("TERRITORY_TEST_ONLINE") == "1", "requires Cloudflare access")
    def test_online_launcher_and_two_players(self):
        with launch("online") as lines:
            invite = wait_for_url(lines, r"https://[a-z0-9-]+\.trycloudflare\.com/\?key=[\w-]+", 150)
            host = build_opener(HTTPCookieProcessor(CookieJar()))
            guest = build_opener(HTTPCookieProcessor(CookieJar()))
            deadline = monotonic() + 20
            while True:
                try:
                    with request(host, invite) as response:
                        origin = response.url
                    break
                except URLError:
                    if monotonic() >= deadline:
                        raise
                    sleep(1)
            with self.assertRaises(HTTPError) as unauthenticated:
                api(guest, origin, "")
            self.assertEqual(unauthenticated.exception.code, 403)
            first = api(host, origin, "", {"size": 4, "mode": "network", "player_name": "Ведущий"})
            with request(guest, urljoin(origin, first["invite"])) as response:
                self.assertEqual(parse_qs(urlsplit(response.url).query), {"room": [first["id"]]})
                self.assertIn(b'id="join-invite"', response.read())
            second = api(guest, origin, f"/{first['id']}/join", {"player_name": "Гость"})
            self.game_between_two_clients(host, guest, origin, first, second)
