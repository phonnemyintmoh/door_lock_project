"""Opt-in actuator middleware. Reuses the fingerprint service's SINGLE USB owner.
Face/password routes and their credential decisions are not rewritten.
"""
import asyncio
import json
import logging
import os

logger = logging.getLogger('door.hardware')
PATHS = {'/recognize', '/unlock', '/fingerprint/verify'}
DENIED = {'denied', 'unknown', 'no_face', 'spoof_suspected'}


def actuate(service, result):
    # Never wait behind another long sensor operation and then apply a stale grant.
    with service.operation('Applying authentication result to the lock…'):
        reply = service.bridge.request('door.open' if result == 'granted' else 'door.deny', timeout=5)
        expected = 'open' if result == 'granted' else 'locked'
        if reply.get('commanded_state') != expected:
            raise RuntimeError('Board did not acknowledge the expected lock command.')
        return {'ok': True, 'commanded_state': expected,
                'note': 'Command acknowledged; no physical door-position sensor is installed.'}


class HardwareMiddleware:
    def __init__(self, app, owner):
        self.app, self.owner = app, owner

    async def __call__(self, scope, receive, send):
        if (scope.get('type') != 'http' or scope.get('method') != 'POST'
                or scope.get('path') not in PATHS):
            return await self.app(scope, receive, send)
        messages = []
        async def capture(message):
            messages.append(message)
        await self.app(scope, receive, capture)
        start = next((m for m in messages if m['type'] == 'http.response.start'), None)
        if start is None or start['status'] != 200:
            for message in messages:
                await send(message)
            return
        raw = b''.join(m.get('body', b'') for m in messages if m['type'] == 'http.response.body')
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            for message in messages:
                await send(message)
            return
        if not isinstance(data, dict) or data.get('result') not in DENIED | {'granted'}:
            for message in messages:
                await send(message)
            return
        try:
            service = self.owner.state.fingerprint
            data['door_control'] = await asyncio.to_thread(actuate, service, data['result'])
        except Exception as error:
            logger.error('Authentication decision=%s; lock command not confirmed: %s', data['result'], error)
            data['door_control'] = {'ok': False, 'error': str(error)}
        body = json.dumps(data).encode('utf-8')
        start = dict(start)
        headers = [(k,v) for k,v in start.get('headers', []) if k.lower() not in (b'content-length', b'etag')]
        headers.append((b'content-length', str(len(body)).encode('ascii')))
        start['headers'] = headers
        await send(start)
        await send({'type': 'http.response.body', 'body': body, 'more_body': False})


def install_hardware(app):
    # Off until wiring and calibration match config.py. No credentials or DB policies change.
    if os.getenv('DOOR_CONTROL_ENABLED', '0') == '1':
        app.add_middleware(HardwareMiddleware, owner=app)