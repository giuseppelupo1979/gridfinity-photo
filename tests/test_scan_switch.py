"""La scansione 3D è spenta di default: nessuna rotta /api/scan/* senza GF_ENABLE_SCAN=1."""
import os, subprocess, sys, tempfile, textwrap

SCRIPT = textwrap.dedent("""
    import os, sys, tempfile
    os.environ["GF_JOBS_DIR"] = tempfile.mkdtemp()
    if sys.argv[1] == "off":
        os.environ.pop("GF_ENABLE_SCAN", None)
    else:
        os.environ["GF_ENABLE_SCAN"] = "1"
    from fastapi.testclient import TestClient
    from backend.app.main import app
    c = TestClient(app, raise_server_exceptions=False)
    print(c.post("/api/scan/sessions", json={}).status_code, c.get("/api/health").status_code)
""")


def status(mode):
    env = {k: v for k, v in os.environ.items() if k != "GF_ENABLE_SCAN"}
    out = subprocess.run([sys.executable, "-c", SCRIPT, mode], capture_output=True, text=True,
                         env=env, cwd=os.getcwd(), timeout=120)
    assert out.returncode == 0, out.stderr[-400:]
    return out.stdout.split()[-2:]


def test_scan_routes_are_off_by_default_and_on_when_asked():
    assert status("off")[0] in ("404", "405"), "rotta di scansione raggiungibile senza GF_ENABLE_SCAN"
    assert status("off")[1] == "200"
    assert status("on")[0] == "200"
