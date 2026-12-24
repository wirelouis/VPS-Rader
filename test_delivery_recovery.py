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

    def test_confirmed_send_does_not_retry_transport_on_local_error(self):
        with patch.object(app,'send',return_value={'message_id':123}) as send:
            with patch.object(app.subscriptions,'delivery',side_effect=sqlite3.OperationalError('local')):
                app.outbox_once()
            with patch('app.time.time',return_value=time.time()+5):
                app.outbox_once()
            send.assert_called_once()
        with app.db() as c:
            self.assertEqual(tuple(c.execute('SELECT delivery_state,message_id FROM outbox').fetchone()),('delivered',123))

    def test_unknown_timeout_not_replayed(self):
        with patch.object(app,'send',side_effect=TimeoutError()) as send:
            app.outbox_once()
            app.init()
            with patch('app.time.time',return_value=time.time()+5):
                app.outbox_once()
            send.assert_called_once()
        self.assertEqual(app.delivery_status()['counts']['unknown'],1)

    def test_interrupted_send_cannot_be_reclaimed(self):
        with patch.object(app,'send',side_effect=SystemExit()):
            with self.assertRaises(SystemExit):
                app.outbox_once()
        app.init()
        with patch.object(app,'send') as send,patch('app.time.time',return_value=time.time()+95):
            app.outbox_once()
            send.assert_not_called()
        self.assertEqual(app.delivery_status()['counts']['unknown'],1)

    def test_definitive_server_error_can_retry(self):
        with patch.object(app,'send',side_effect=[app.TelegramError(503),{'message_id':2}]) as send:
            app.outbox_once()
            with patch('app.time.time',return_value=time.time()+5):
                app.outbox_once()
            self.assertEqual(send.call_count,2)
        self.assertEqual(app.delivery_status()['counts']['delivered'],1)

    def test_dispatch_checks_only_recipient_rules(self):
        with app.db(write=True) as c:
            c.execute("DELETE FROM subs")
            for cid in range(300):
                app.features.add_rule(c,cid,{'merchant':['dmit']})
        self.bounce()
        with patch.object(app.features,'match',wraps=app.features.match) as match,patch.object(app,'send') as send:
            app.outbox_once()
            self.assertEqual(send.call_count,30)
            self.assertEqual(match.call_count,30)

    def test_private_cancellation_and_anonymous_coverage(self):
        self.t.obs('stockping','out',self.t.n+2)
        with patch.object(app,'send') as send:
            app.outbox_once()
            send.assert_not_called()
        with app.db() as c:
            self.assertEqual(app.subscriptions.list_for(c,42)['items'][0]['last_delivery'],'soldout')
            self.assertEqual(app.subscriptions.list_for(c,43)['items'],[])
        self.assertEqual(app.watch_coverage(app.products()),dict(total=1,verified=1,special=1,special_fast=1))

    def test_ppflight_cross_source_confirmation_still_delivers(self):
        with app.db(write=True) as c:
            c.execute("DELETE FROM outbox")
            c.execute("DELETE FROM events")
        item = self.t.item('ppflight', '73')
        app.add_sub(42, 'ppflight:73')
        self.t.obs('ppflight', 'out', self.t.n, item=item)
        self.t.obs('stockping', 'in', self.t.n + 1, item=item)
        # Official API catches up with in-stock before outbox dispatches.
        self.t.obs('ppflight', 'in', self.t.n + 2, item=item)
        with patch.object(app, 'send', return_value={'message_id': 99}) as send:
            app.outbox_once()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], 42)
        with app.db() as c:
            row = c.execute("SELECT delivery_state FROM outbox WHERE chat=42 AND event IN (SELECT id FROM events WHERE product='ppflight:73')").fetchone()
            self.assertEqual(row[0], 'delivered')

    def test_ppflight_cross_source_soldout_cancels_delivery(self):
        with app.db(write=True) as c:
            c.execute("DELETE FROM outbox")
            c.execute("DELETE FROM events")
        item = self.t.item('ppflight', '73')
        app.add_sub(42, 'ppflight:73')
        self.t.obs('ppflight', 'out', self.t.n, item=item)
        self.t.obs('stockping', 'in', self.t.n + 1, item=item)
        self.t.obs('ppflight', 'out', self.t.n + 2, item=item)
        with patch.object(app, 'send') as send:
            app.outbox_once()
            send.assert_not_called()
        with app.db() as c:
            row = c.execute("SELECT delivery_state,last_error FROM outbox WHERE chat=42 AND event IN (SELECT id FROM events WHERE product='ppflight:73')").fetchone()
            self.assertEqual(tuple(row), ('cancelled', 'soldout'))

