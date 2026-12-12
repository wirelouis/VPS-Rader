"""Exercise ingestion and delivery together, without Telegram or external traffic."""
import sqlite3
import time
import unittest
from unittest.mock import patch
import app
import test_app


class DeliveryRecovery(unittest.TestCase):
    def setUp(self):
        self.t = test_app.TestRadar()
        self.old = app.ENGINE
        self.t.setUp()
        self.addCleanup(setattr, app, 'ENGINE', self.old)
        self.addCleanup(self.t.tearDown)
        self.t.n = int(time.time()) - 10
        app.add_sub(42, 'dmit:186')
        self.t.obs('stockping', 'out')
        self.t.obs('stockping', 'in', self.t.n + 1)

    def bounce(self):
        self.t.obs('stockping', 'out', self.t.n + 2)
        self.t.obs('stockping', 'in', self.t.n + 3)

    def test_bounce_before_dispatch_uses_latest_event(self):
        self.bounce()
        app.init()
        with patch.object(app,'send') as send:
            app.outbox_once()
            app.outbox_once()
            send.assert_called_once()
        with app.db() as c:
            self.assertEqual(c.execute("SELECT event FROM outbox WHERE delivery_state='delivered'").fetchone()[0],3)

    def test_cooldown_is_per_recipient(self):
        with patch.object(app,'send') as send:
            app.outbox_once()
            app.add_sub(43,'dmit:186')
            self.bounce()
            app.outbox_once()
            self.assertEqual([x.args[0] for x in send.call_args_list],[42,43])

    def test_bounce_respects_rate_limit_and_final_soldout(self):
        with patch.object(app,'send',side_effect=app.TelegramError(429,40)):
            app.outbox_once()
        self.bounce()
        with patch.object(app,'send') as send:
            app.outbox_once()
            self.t.obs('stockping','out',self.t.n+4)
            with patch('app.time.time',return_value=time.time()+42):
                app.outbox_once()
            send.assert_not_called()
