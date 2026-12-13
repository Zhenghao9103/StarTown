"""Browser/HTTP integration on disposable storage and fake runtime fixtures."""
from unittest.mock import patch
from playwright.sync_api import sync_playwright, expect
import test_desktop_console
import unittest

class DesktopUI(unittest.TestCase):
    def test_controls(self):
        fixture = test_desktop_console.DesktopTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        h = fixture.h
        _, owner, url, remote = h.ready_fixture()
        with patch('desktop_console.webbrowser.open',return_value=True) as opened, sync_playwright() as p:
            browser=p.chromium.launch(channel='msedge',args=['--disable-gpu'])
            page=browser.new_page()
            page.set_default_timeout(4000)
            page.goto(h.origin)
            def button(name):
                return page.locator('#classic-actions [data-action="'+name+'"]')
            expect(page.locator('#demo-mode')).to_be_hidden(timeout=1200)
            expect(button('open')).to_be_enabled()
            self.assertEqual(page.locator('#classic-actions button:enabled').count(),8)
            self.assertTrue(h.calls.empty())
            button('open').click()
            expect(button('open')).to_be_enabled()
            opened.assert_called_once_with(url)
            page.once('dialog',lambda dlg:dlg.dismiss())
            button('release').click()
            self.assertTrue(h.calls.empty())
            page.once('dialog',lambda dlg:dlg.accept())
            button('release').click()
            args,_=h.calls.get(timeout=4)
            self.assertEqual((args['command'],args['runtime_id']),('stop',owner.runtime_id))
            expect(button('cancel')).to_be_disabled()
            browser.close()
