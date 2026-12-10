"""SQLite storage. One writer thread batches inserts so the data path never waits on disk."""
import queue
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY, name TEXT, started TEXT, ended TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS samples(run_id TEXT, t REAL, sensor TEXT, channel TEXT, value REAL, quality TEXT);
CREATE INDEX IF NOT EXISTS ix_samples_run ON samples(run_id, sensor, channel, t);
"""


class Store:
    def __init__(self, path):
        self.path = str(path)
        con = sqlite3.connect(self.path)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        con.commit()
        con.close()
        self.q = queue.Queue()
        self._idle = threading.Event()
        self._idle.set()
        threading.Thread(target=self._writer, daemon=True).start()

    def put(self, kind, row):
        self._idle.clear()
        self.q.put((kind, row))

    def flush(self, timeout=3.0):
        self._idle.clear()
        self.q.put(None)
        self._idle.wait(timeout)

    def _writer(self):
        con = sqlite3.connect(self.path)
        pending = 0
        while True:
            try:
                item = self.q.get(timeout=0.4)
            except queue.Empty:
                if pending:
                    con.commit()
                    pending = 0
                if self.q.empty():
                    self._idle.set()
                continue
            if item is None:
                con.commit()
                pending = 0
                if self.q.empty():
                    self._idle.set()
                continue
            kind, row = item
            try:
                if kind == "sample":
                    con.execute("INSERT INTO samples VALUES(?,?,?,?,?,?)", row)
                elif kind == "run_start":
                    con.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?)", row)
                elif kind == "run_end":
                    con.execute("UPDATE runs SET ended=? WHERE run_id=?", row)
                pending += 1
            except Exception as exc:  # keep the writer alive
                print("store error:", exc)
            if pending >= 200:
                con.commit()
                pending = 0

    def _con(self):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        return con

    def runs(self):
        self.flush()
        con = self._con()
        rows = con.execute(
            "SELECT r.run_id, r.name, r.started, r.ended, r.source, "
            "(SELECT COUNT(*) FROM samples s WHERE s.run_id=r.run_id) AS n_samples "
            "FROM runs r ORDER BY r.started DESC LIMIT 100").fetchall()
        con.close()
        return [dict(r) for r in rows]

    def run(self, run_id):
        self.flush()
        con = self._con()
        r = con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        con.close()
        return dict(r) if r else None

    def samples(self, run_id):
        self.flush()
        con = self._con()
        rows = con.execute("SELECT t, sensor, channel, value, quality FROM samples WHERE run_id=? ORDER BY t, rowid",
                           (run_id,)).fetchall()
        con.close()
        return rows

    def delete_run(self, run_id):
        self.flush()
        con = self._con()
        con.execute("DELETE FROM samples WHERE run_id=?", (run_id,))
        con.execute("DELETE FROM runs WHERE run_id=?", (run_id,))
        con.commit()
        con.close()
