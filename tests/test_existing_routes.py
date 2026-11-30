"""Compare original route prefix against the integrated app with camera hardware stubbed.
This does not test InsightFace inference or real camera access.
"""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import db


class ExistingRouteTests(unittest.TestCase):
    def test_original_routes_keep_same_responses(self):
        source = (ROOT / 'api.py').read_text()
        original = source.split('\n\n# Fingerprint addition: all original routes above remain unchanged.')[0]
        def exercise(code, directory):
            class FaceStub:
                def __init__(self): self.conn = db.connect(Path(directory) / 'door.db')
                def enroll(self, name, role, **kwargs): return db.add_user(self.conn, name, role)
                def recognize(self, **kwargs): return {'result': 'no_face'}
                def reload(self): pass
            fake_face = types.ModuleType('face'); fake_face.FaceModule = FaceStub
            namespace = {'__name__': 'route_regression', '__file__': str(ROOT / 'api.py')}
            results = []
            before = os.getcwd()
            try:
                os.chdir(directory)
                with patch.dict(sys.modules, {'face': fake_face, 'cv2': types.ModuleType('cv2')}):
                    exec(compile(code, str(ROOT / 'api.py'), 'exec'), namespace)
                with TestClient(namespace['app']) as client:
                    cases = [
                        ('GET','/pin',None), ('GET','/users',None),
                        ('POST','/enroll',{'name':'Alice'}), ('POST','/recognize',{}),
                        ('POST','/pin',{'new':'123456'}), ('POST','/unlock',{'pin':'123456'}),
                        ('POST','/logout',{}), ('GET','/users',None),
                        ('POST','/fingerprint/enroll',{'name':'Not permitted'}),
                        ('POST','/login',{'pin':'000000'}), ('POST','/login',{'pin':'123456'}),
                        ('GET','/users',None), ('POST','/unlock',{'pin':'999999'}),
                        ('DELETE','/users/1',None), ('GET','/users',None),
                    ]
                    for method,url,payload in cases:
                        r=client.request(method,url,json=payload) if payload is not None else client.request(method,url)
                        value=r.json()
                        if url == '/users' and r.status_code == 200:
                            value=[{k:v for k,v in row.items() if k!='created_at'} for row in value]
                        if url == '/fingerprint/enroll':
                            if 'fingerprint' in namespace['app'].state._state:
                                self.assertEqual(r.status_code,401)
                            continue
                        results.append((method,url,r.status_code,value))
            finally:
                os.chdir(before)
                namespace['face'].conn.close()
            return results
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            self.assertEqual(exercise(original,a), exercise(source,b))


if __name__ == '__main__': unittest.main()
