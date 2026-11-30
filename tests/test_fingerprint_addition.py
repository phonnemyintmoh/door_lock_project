"""No hardware required. Fakes exist only here, never in the application."""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import db
from fingerprint import FingerprintError, FingerprintService, SerialBridge


class FakeBridge:
    sensor_id = 'test-reader'
    def __init__(self):
        self.match = {'result': 'matched', 'slot': 0}
        self.fail = None
        self.calls = []
    def request(self, operation, **kwargs):
        self.calls.append((operation, kwargs))
        if operation == self.fail:
            raise FingerprintError('reader unavailable')
        if operation == 'status':
            return {'ready': True, 'capacity': 20, 'first_slot': 0}
        if operation in ('enroll', 'delete'):
            return {'slot': kwargs['slot']}
        return self.match
    def close(self):
        pass


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'door.db'
        c = db.connect(self.path); c.close()
        self.bridge = FakeBridge()
        self.service = FingerprintService(self.path, self.bridge)
    def tearDown(self):
        self.temp.cleanup()
    def test_enroll_match_and_access_log(self):
        record = self.service.enroll('Alice')
        self.assertEqual(record['slot'], 0)
        result = self.service.verify()
        self.assertEqual((result['result'], result['name']), ('granted', 'Alice'))
        with self.service.connection() as c:
            row = c.execute('SELECT method,result FROM access_logs').fetchone()
            self.assertEqual(tuple(row), ('fingerprint', 'granted'))
    def test_only_active_mapping_can_grant(self):
        self.assertEqual(self.service.verify()['result'], 'denied')
        record = self.service.enroll('Alice')
        with self.service.connection() as c:
            c.execute('UPDATE users SET is_active=0 WHERE id=?', (record['user_id'],))
        self.assertEqual(self.service.verify()['result'], 'denied')
    def test_enroll_existing_user_does_not_duplicate(self):
        with self.service.connection() as c:
            uid = c.execute("INSERT INTO users(name) VALUES ('Existing')").lastrowid
        result = self.service.enroll('', uid)
        self.assertEqual(result['user_id'], uid)
        with self.service.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM users').fetchone()[0], 1)
    def test_failures_reserve_slots_and_create_no_user(self):
        self.bridge.fail = 'enroll'
        with self.assertRaises(FingerprintError): self.service.enroll('Never saved')
        with self.service.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM users').fetchone()[0], 0)
        self.assertEqual(self.service.list_templates()[0]['state'], 'failed')
        self.bridge.fail = None
        self.assertEqual(self.service.enroll('Next')['slot'], 1)
    def test_failed_delete_disables_then_retry_removes(self):
        record = self.service.enroll('Alice')
        self.bridge.fail = 'delete'
        with self.assertRaises(FingerprintError): self.service.delete(record['id'])
        self.assertEqual(self.service.verify()['result'], 'denied')
        self.bridge.fail = None
        self.service.delete(record['id'])
        self.assertEqual(self.service.list_templates(), [])
        self.assertEqual(self.service.enroll('Next')['slot'], 1)
    def test_unknown_no_finger_and_hardware_failure_never_grant(self):
        for outcome in ['unknown', 'no_finger']:
            self.bridge.match = {'result': outcome}
            self.assertEqual(self.service.verify()['result'], 'denied')
        self.bridge.fail = 'search'
        with self.assertRaises(FingerprintError): self.service.verify()
    def test_malformed_match_rejected(self):
        self.service.enroll('Alice')
        for slot in [None, -1, True, '0']:
            self.bridge.match = {'result': 'matched', 'slot': slot}
            with self.assertRaises(FingerprintError): self.service.verify()
    def test_parallel_operation_rejected_and_progress_visible(self):
        with self.service.operation('Busy enrolling'):
            with self.assertRaises(FingerprintError) as caught: self.service.verify()
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(self.service.status()['message'], 'Busy enrolling')
    def test_restart_quarantines_pending_enrollment(self):
        with self.service.connection() as c:
            c.execute("INSERT INTO fingerprint_templates(sensor_id,slot,state) VALUES ('test-reader',3,'pending')")
        restarted = FingerprintService(self.path, self.bridge)
        self.assertEqual(restarted.list_templates()[0]['state'], 'failed')


class TransportTests(unittest.TestCase):
    def test_partial_lines_stale_reply_progress_and_final(self):
        bridge = SerialBridge()
        events = []
        class Port:
            is_open = True
            def write(self, raw):
                request = json.loads(raw)
                common = {'v': 1, 'id': request['id'], 'sensor_id': bridge.sensor_id}
                replies = ['READY', json.dumps({'id': 'old'}),
                           json.dumps({**common, 'type': 'progress', 'message': 'Lift finger'}),
                           json.dumps({**common, 'type': 'result', 'ok': True, 'result': 'matched', 'slot': 4})]
                self.data = bytearray(('\n'.join(replies) + '\n').encode())
            def read(self, size):
                data = self.data[:size]; del self.data[:size]; return bytes(data)
        bridge.serial = Port()
        with patch.object(bridge, '_connect'):
            result = bridge.request('search', progress=events.append)
        self.assertEqual(result['slot'], 4)
        self.assertEqual(events, ['Lift finger'])
    def test_unconfigured_and_legacy_firmware_timeout(self):
        bridge = SerialBridge(); bridge.port = ''
        with self.assertRaises(FingerprintError): bridge.request('status')
        class Port:
            is_open = True
            closed = False
            def write(self, raw): pass
            def read(self, size): return b''
            def close(self): self.closed = True
        port = Port(); bridge.serial = port
        with patch.object(bridge, '_connect'):
            with self.assertRaises(FingerprintError) as caught:
                bridge.request('status', timeout=0.001)
        self.assertEqual(caught.exception.status, 504)
        self.assertTrue(port.closed)


class ApiTests(unittest.TestCase):
    def test_fingerprint_registration_guard_and_no_client_supplied_match(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from fingerprint_api import install_fingerprint
        from fastapi import HTTPException, Request
        with tempfile.TemporaryDirectory() as directory:
            conn = db.connect(Path(directory) / 'door.db')
            app = FastAPI()
            def guard(request: Request):
                if request.headers.get('x-test-session') != 'allowed':
                    raise HTTPException(401, 'locked')
            service = install_fingerprint(app, conn, guard)
            service.bridge = FakeBridge()
            with TestClient(app) as client:
                self.assertEqual(client.get('/fingerprints').status_code, 401)
                self.assertEqual(client.post('/fingerprint/enroll', json={'name': 'Alice'}).status_code, 401)
                headers = {'x-test-session': 'allowed'}
                result = client.post('/fingerprint/enroll', json={'name': 'Alice'}, headers=headers)
                self.assertEqual(result.status_code, 200)
                service.bridge.match = {'result': 'unknown'}
                self.assertEqual(client.post('/fingerprint/verify', json={'result': 'matched', 'slot': 0}).json()['result'], 'denied')
                self.assertEqual(client.get('/fingerprint-ui.js').status_code, 200)
            conn.close()


if __name__ == '__main__':
    unittest.main()
