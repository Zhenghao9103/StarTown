"""Offline desktop adapter tests. Never call Colab."""
import unittest
import test_startup_console as fixtures
from desktop_console import DesktopConsole


class DesktopTests(unittest.TestCase):
    def setUp(self):
        h = self.h = fixtures.ConsoleTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        h.server.console = h.console = DesktopConsole(h.ctl, h.store, run=h.console.run)

    def test_release_requires_matching_confirmation(self):
        h = self.h
        _, owner, _, _ = h.ready_fixture()
        data = h.request('/api/state')[1]
        self.assertEqual(data['view']['releaseTarget'], owner.runtime_id)
        for payload in [{}, {'confirmed': True}, {'runtime_id':'wrong','confirmed':True},
                        {'runtime_id':owner.runtime_id,'confirmed':False}]:
            self.assertGreaterEqual(h.request('/api/action',dict(key='release',**payload))[0],400)
        self.assertTrue(h.calls.empty())
        body = dict(key='release', runtime_id=owner.runtime_id, confirmed=True)
        self.assertEqual(h.request('/api/action',body)[0],202)
        args,_ = h.calls.get(timeout=2)
        self.assertEqual(args['command'],'stop')
        self.assertEqual(args['runtime_id'],owner.runtime_id)
        self.assertEqual(h.request('/api/action',body)[0],409)
        self.assertEqual(h.request('/api/cancel',{})[0],409)

    def test_refresh(self):
        self.verify_command('check','check')

    def test_upload(self):
        self.verify_command('upload','upload-outputs')

    def test_reconnect(self):
        self.verify_command('reconnect','reconnect')

    def verify_command(self,key,cmd):
        h = self.h
        if key!='check':
            self.assertEqual(h.request('/api/action',dict(key=key))[0],409)
            h.ready_fixture()
        self.assertEqual(h.request('/api/action',dict(key=key),origin='http://example.com')[0],403)
        self.assertEqual(h.request('/api/action',dict(key=key))[0],202)
        args,_ = h.calls.get(timeout=2)
        self.assertEqual(args['command'],cmd)
        if key!='check':
            self.assertTrue(args['no_open_browser'])
        self.assertFalse(h.request('/api/state')[1]['view']['buttons']['release'])
        self.assertEqual(h.start()[0],409)
