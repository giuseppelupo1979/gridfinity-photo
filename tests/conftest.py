"""I test non devono mai toccare jobs/ del progetto: l'app legge la cartella da
GF_JOBS_DIR, impostata qui prima che qualunque test importi backend.app.main."""
import os, tempfile

os.environ.setdefault("GF_JOBS_DIR", tempfile.mkdtemp(prefix="gf-test-jobs-"))
