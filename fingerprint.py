"""Additive PC-side fingerprint service. Hardware uses the contract in FINGERPRINT_SETUP.md.
No fingerprint match is accepted from the browser. No mock mode is provided.
"""
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager


class FingerprintError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


class SerialBridge:
    """One persistent USB connection; request IDs reject stale/unrelated responses."""
    def __init__(self):
        self.port = os.getenv("FINGERPRINT_PORT", "")
        self.sensor_id = os.getenv("FINGERPRINT_SENSOR_ID", "front-door")
        self.serial = None
        self.lock = threading.Lock()

    def _connect(self):
        if not self.port:
            raise FingerprintError("Fingerprint not configured. Set FINGERPRINT_PORT and restart the server.")
        try:
            import serial
        except ImportError:
            raise FingerprintError("Install pyserial in the server's Python environment.")
        try:
            if self.serial is None or not self.serial.is_open:
                options = {"exclusive": True} if os.name == "posix" else {}
                self.serial = serial.Serial(self.port, 115200, timeout=0.2, write_timeout=2, **options)
                time.sleep(2)  # let the board boot after opening USB
                self.serial.reset_input_buffer()
        except (OSError, serial.SerialException) as error:
            self.close()
            raise FingerprintError("Cannot open the fingerprint board. Check USB, port, and close Thonny.") from error

    def close(self):
        if self.serial is not None:
            try:
                self.serial.close()
            except OSError:
                pass
            self.serial = None

    def request(self, operation, timeout=8, progress=None, **parameters):
        with self.lock:
            self._connect()
            request_id = uuid.uuid4().hex
            packet = {"v": 1, "id": request_id, "sensor_id": self.sensor_id,
                      "op": operation if operation.startswith("door.") else "fingerprint." + operation, **parameters}
            deadline = time.monotonic() + timeout
            try:
                self.serial.write((json.dumps(packet) + "\n").encode("utf-8"))
                buffer = bytearray()
                while time.monotonic() < deadline:
                    chunk = self.serial.read(1)
                    if not chunk:
                        continue
                    buffer.extend(chunk)
                    if len(buffer) > 4096:
                        raise FingerprintError("Fingerprint board sent an oversized response.")
                    if chunk != b"\n":
                        continue
                    line = bytes(buffer).strip()
                    buffer.clear()
                    try:
                        reply = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue  # ignore legacy READY/PONG/debug lines
                    if not isinstance(reply, dict) or reply.get("id") != request_id:
                        continue
                    if type(reply.get("v")) is not int or reply["v"] != 1 or reply.get("sensor_id") != self.sensor_id:
                        raise FingerprintError("Fingerprint protocol or sensor identity does not match.")
                    if reply.get("type") == "progress":
                        if progress:
                            progress(str(reply.get("message", "Follow the reader instructions."))[:240])
                        continue
                    if reply.get("type") != "result" or type(reply.get("ok")) is not bool:
                        raise FingerprintError("Fingerprint board sent an invalid response.")
                    if not reply["ok"]:
                        raise FingerprintError(str(reply.get("error", "Fingerprint reader failed."))[:240])
                    return reply
            except FingerprintError:
                self.close()
                raise
            except Exception as error:
                # Includes pySerial errors; never turn communication errors into a successful match.
                self.close()
                raise FingerprintError("Fingerprint communication failed. Check USB and board firmware.") from error
            self.close()
            raise FingerprintError("No board reply. Check USB, close other serial apps, and upload the matching Uno fingerprint bridge firmware.", 504)


SCHEMA = """
CREATE TABLE IF NOT EXISTS fingerprint_templates (
    id INTEGER PRIMARY KEY,
    sensor_id TEXT NOT NULL,
    slot INTEGER NOT NULL CHECK(slot >= 0),
    user_id INTEGER REFERENCES users(id),
    state TEXT NOT NULL CHECK(state IN ('pending','active','failed','deleting','deleted')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(sensor_id, slot)
);
"""


class FingerprintService:
    def __init__(self, database_path, bridge=None):
        self.database_path = str(database_path)
        self.bridge = bridge or SerialBridge()
        self.lock = threading.Lock()
        self.message = "Reader has not been checked yet."
        self._busy = False
        with self.connection() as conn:
            conn.executescript(SCHEMA)
            # A previous crash may have stored a template without finishing the mapping.
            # Reserve those slots permanently until an administrator removes them explicitly.
            conn.execute("UPDATE fingerprint_templates SET state='failed' WHERE state='pending'")

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.database_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @contextmanager
    def operation(self, message):
        if not self.lock.acquire(blocking=False):
            raise FingerprintError("Another fingerprint operation is running. Wait for it to finish.", 409)
        self._busy = True
        self.message = message
        try:
            yield
        except FingerprintError as error:
            self.message = str(error)
            raise
        finally:
            self._busy = False
            self.lock.release()

    def progress(self, message):
        self.message = message

    def status(self):
        try:
            with self.operation("Checking the fingerprint reader…"):
                info = self.bridge.request("status")
                if info.get("ready") is not True:
                    raise FingerprintError("Board is connected, but the fingerprint sensor is not ready.")
                self.message = "Fingerprint reader ready."
                return {"ready": True, "busy": False, "message": self.message}
        except FingerprintError as error:
            return {"ready": False, "busy": self._busy, "message": self.message if self._busy else str(error)}

    def list_templates(self):
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT f.id, f.slot, f.sensor_id, f.state, f.created_at, f.user_id, u.name, u.is_active "
                "FROM fingerprint_templates f LEFT JOIN users u ON u.id=f.user_id "
                "WHERE f.sensor_id=? AND f.state != 'deleted' ORDER BY f.id DESC",
                (self.bridge.sensor_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def enroll(self, name, user_id=None):
        with self.operation("Place your finger on the sensor and follow its instructions."):
            with self.connection() as conn:
                if user_id is not None:
                    user = conn.execute("SELECT name FROM users WHERE id=? AND is_active=1", (user_id,)).fetchone()
                    if user is None:
                        raise FingerprintError("Choose an active registered user.", 404)
                    name = user["name"]
                elif not name.strip():
                    raise FingerprintError("Enter a name or choose an existing user.", 422)
            info = self.bridge.request("status")
            capacity, first = info.get("capacity"), info.get("first_slot")
            if info.get("ready") is not True or type(capacity) is not int or type(first) is not int or not (0 < capacity <= 100000 and first >= 0):
                raise FingerprintError("Reader firmware must report ready, capacity and first_slot before enrollment.")
            with self.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                used = {r[0] for r in conn.execute("SELECT slot FROM fingerprint_templates WHERE sensor_id=?", (self.bridge.sensor_id,))}
                slot = next((n for n in range(first, first + capacity) if n not in used), None)
                if slot is None:
                    raise FingerprintError("No unused fingerprint slots remain. Reconcile the database and reader before reusing slots.", 409)
                row_id = conn.execute("INSERT INTO fingerprint_templates(sensor_id,slot,state) VALUES (?,?,'pending')", (self.bridge.sensor_id, slot)).lastrowid
            try:
                reply = self.bridge.request("enroll", timeout=65, progress=self.progress, slot=slot)
                if type(reply.get("slot")) is not int or reply["slot"] != slot:
                    raise FingerprintError("Enrollment slot did not match the reserved slot.")
                with self.connection() as conn:
                    if user_id is None:
                        user_id = conn.execute("INSERT INTO users(name,role) VALUES (?,'user')", (name.strip(),)).lastrowid
                    elif not conn.execute("SELECT 1 FROM users WHERE id=? AND is_active=1", (user_id,)).fetchone():
                        raise FingerprintError("User was removed during enrollment; the slot must be cleaned up.", 409)
                    conn.execute("UPDATE fingerprint_templates SET user_id=?,state='active' WHERE id=?", (user_id, row_id))
            except Exception:
                with self.connection() as conn:
                    conn.execute("UPDATE fingerprint_templates SET state='failed' WHERE id=?", (row_id,))
                raise
            self.message = "Fingerprint enrolled."
            return {"id": row_id, "user_id": user_id, "name": name.strip(), "slot": slot, "result": "enrolled"}

    def verify(self):
        with self.operation("Place your finger on the reader."):
            try:
                reply = self.bridge.request("search", timeout=35, progress=self.progress)
            except FingerprintError:
                with self.connection() as conn:
                    conn.execute("INSERT INTO access_logs(user_id,method,result,score) VALUES(NULL,'fingerprint','unavailable',NULL)")
                raise
            outcome = reply.get("result")
            if outcome not in {"matched", "unknown", "no_finger"}:
                raise FingerprintError("Reader returned an invalid search result.")
            if outcome == "matched" and (type(reply.get("slot")) is not int or reply["slot"] < 0):
                raise FingerprintError("Reader returned an invalid fingerprint slot.")
            with self.connection() as conn:
                user = None
                if outcome == "matched":
                    user = conn.execute(
                        "SELECT u.id,u.name FROM fingerprint_templates f JOIN users u ON u.id=f.user_id "
                        "WHERE f.sensor_id=? AND f.slot=? AND f.state='active' AND u.is_active=1",
                        (self.bridge.sensor_id, reply["slot"]),
                    ).fetchone()
                granted = user is not None
                reason = "matched" if granted else "not_registered" if outcome == "matched" else outcome
                conn.execute("INSERT INTO access_logs(user_id,method,result,score) VALUES(?,'fingerprint',?,NULL)", (user["id"] if user else None, "granted" if granted else "denied"))
            self.message = "Access granted." if granted else "Access denied: " + reason.replace("_", " ") + "."
            # Same boundary as existing face/password routes: return a decision; do not move the lock.
            return {"result": "granted" if granted else "denied", "method": "fingerprint", "reason": reason,
                    "user_id": user["id"] if user else None, "name": user["name"] if user else None}

    def delete(self, template_id):
        with self.operation("Removing the fingerprint from the reader…"):
            with self.connection() as conn:
                row = conn.execute("SELECT * FROM fingerprint_templates WHERE id=? AND sensor_id=? AND state!='deleted'", (template_id, self.bridge.sensor_id)).fetchone()
                if row is None:
                    raise FingerprintError("Fingerprint record not found.", 404)
                # Disable authorization before issuing any destructive hardware command.
                conn.execute("UPDATE fingerprint_templates SET state='deleting' WHERE id=?", (template_id,))
            reply = self.bridge.request("delete", slot=row["slot"])
            if type(reply.get("slot")) is not int or reply["slot"] != row["slot"]:
                raise FingerprintError("Reader did not confirm the requested slot deletion.")
            with self.connection() as conn:
                conn.execute("UPDATE fingerprint_templates SET state='deleted' WHERE id=?", (template_id,))
            self.message = "Fingerprint removed."
            return {"removed": template_id}
