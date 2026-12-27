"""Run the extracted Windows apps from an unrelated path with a disposable catalogue."""
import json
import os
import subprocess as sp
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from afterimage import __version__, media, models
from tests.test_worker import fixture


def verify(folder, work):
    home = work / "临时 资料库"
    env = dict(os.environ, AFTERIMAGE_HOME=str(home), QT_QPA_PLATFORM="offscreen",
               CUDA_VISIBLE_DEVICES="-1", PYTHONUTF8="1")
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)

    def cli(*args, expected=0):
        result = sp.run([folder / "Afterimage-CLI.exe", *map(str, args)], check=False, cwd=work, env=env,
                        capture_output=True, timeout=25, creationflags=media.HIDDEN)
        assert result.returncode == expected, result.stderr.decode("utf8", "replace")
        return json.loads(result.stderr if expected else result.stdout)

    assert cli("doctor")["version"] == __version__
    if not (folder / "skills/afterimage/SKILL.md").is_file():
        raise FileNotFoundError("Missing Agent instructions")
    revision = cli("skill", "--info")["revision"]
    assert cli("skill", "--known", revision) == dict(name="afterimage", revision=revision, unchanged=True)
    assert cli("skill")["skill"] == (folder / "skills/afterimage/SKILL.md").read_text("utf-8-sig")
    db = home / "catalog.sqlite3"
    assert not db.exists()
    with sp.Popen([folder / "Afterimage.exe"], cwd=work, env=env) as process:
        try:
            import sqlite3
            for _ in range(100):
                assert process.poll() is None, process.returncode
                if db.exists():
                    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
                    try:
                        if conn.execute("SELECT 1 FROM control WHERE name='welcome_seen'").fetchone():
                            break
                    except sqlite3.OperationalError:
                        pass
                    finally:
                        conn.close()
                time.sleep(.1)
            else:
                raise TimeoutError("First launch did not display the guide")
            cli("quit")
            assert process.wait(8) == 0
        finally:
            if process.poll() is None:
                process.terminate()
    print("First launch, guide and quit OK", flush=True)
    cfg = fixture(work)
    assert (folder / "skills/afterimage/references/prompts.md").is_file(), "Missing prompt writing guide"
    identifiers = {}
    for role, directory in (("visual", "prompts"), ("audio", "prompts/audio")):
        packs = sorted((folder / directory).glob("*.json"))
        assert packs, f"Missing external {role} prompt examples"
        for path in packs:
            cfg[role] = dict(cfg[role], prompt_files={"fixture": str(path)})
            models.save(home, cfg)
            diagnosed = cli("doctor")["models"]
            assert "prompt_pack" not in diagnosed["asr"]
            assert diagnosed[role]["prompt_file"] == path.name
            identifiers[role] = diagnosed[role]["prompt_pack"]
    film = work / "海岸 01.mkv"
    sub = film.with_suffix(".srt")
    sub.write_text("1\n00:00:00,120 --> 00:00:02,100\n窗外在下雨\n", encoding="utf8")
    media.ffmpeg("-f", "lavfi", "-i", "color=white:s=320x180:r=25:d=4",
                 "-f", "lavfi", "-i", "sine=frequency=500:duration=4", "-c:v", "ffv1", film)
    assert cli("add", film, "--title", "海岸")["items"][0]["id"] == 1
    # The console and windowed launchers share the same dispatch. Exercise
    # the real windowed parent spawning the detached worker with no console.
    sp.run([folder / "Afterimage.exe", "start"], cwd=work, env=env, check=True, timeout=15)
    deadline = time.monotonic() + 40
    while True:
        status = cli("status")
        if not status["worker"] and status["intent"] != "run":
            break
        if time.monotonic() > deadline:
            raise TimeoutError(status)
        time.sleep(.2)
    assert not status["failures"] and status["progress"] == 1, status
    scope = ["--title", "海岸", "--through", "1"]
    assert cli("query", "--title", "海岸", "--through", "1@00:01", "--search", "窗外")["items"] == []
    assert cli("query", *scope, "--search", "窗外")["items"]
    for role, fingerprint in identifiers.items():
        item = cli("query", *scope, "--layer", role)["items"][0]
        assert cli("get", item["ref"], *scope)["items"][0]["evidence"]["prompt_pack"] == fingerprint
    item = cli("query", *scope, "--layer", "visual")["items"][0]
    output = work / "核对.jpg"
    cli("board", item["ref"], *scope, "--out", output)
    assert output.read_bytes().startswith(b"\xff\xd8")
    print("Import, background worker, three layers, progress boundary and board OK")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run smoke checks without Python optimisation")
    with TemporaryDirectory(prefix="Afterimage smoke ") as path:
        verify(Path(sys.argv[1]).resolve(), Path(path))
