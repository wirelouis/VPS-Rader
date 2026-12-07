"""P5: offline checks of public response evidence and error classification."""
import json
import pathlib
import socket
import sys
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / 'tools'))
from http_evidence import EvidenceClient, error_class, safe_url, summarize
from inventory import Client, FetchError


class Diagnostics(unittest.TestCase):
    def test_url_removes_credentials_query_and_unknown_paths(self):
        s = safe_url('https://user:pass@example.com/api/public/private-secret?key=abc#frag')
        self.assertEqual(s, 'https://example.com/api/public/<path>')

    def test_response_shape_excludes_values(self):
        s = summarize({'products': [{'id':'private-value','stock':False,'updated_at':'2026-12-07','cookie':'secret-cookie'}]})
        self.assertEqual(s['wrappers']['products']['row_fields']['id'], {'string':1})
        self.assertEqual(s['wrappers']['products']['stock_time_examples'], [{'stock':False}])
        self.assertNotIn('private-value', json.dumps(s))
        self.assertNotIn('secret-cookie', json.dumps(s))

    def test_error_classes(self):
        for error, kind in [(urllib.error.URLError(socket.gaierror(-3,'dns')), 'dns'),
                            (TimeoutError(), 'timeout'), (FetchError('HTTP 429',60),'http_error'),
                            (ValueError('bad shape'),'invalid_response'),
                            (json.JSONDecodeError('x','x',0),'json_decode')]:
            self.assertEqual(error_class(error), kind)

    def test_json_response_returned_unchanged(self):
        c=EvidenceClient();c.label='fixture';body=b'{"products":[{"stock":false,"id":"x"}]}'
        expected=(200,{'Content-Type':'application/json','Set-Cookie':'secret'},body,'https://example.com/v1/products')
        with patch.object(Client,'get',return_value=expected):
            self.assertEqual(c.get('https://example.com/v1/products'),expected)
        entry=c.entries[0]
        self.assertEqual(entry['source'],'fixture');self.assertEqual(entry['http_status'],200)
        self.assertIn('json_shape',entry);self.assertNotIn('secret',json.dumps(entry))

    def test_failed_request_records_retry_without_suppressing_error(self):
        c=EvidenceClient()
        with patch.object(Client,'get',side_effect=FetchError('HTTP 429',90)):
            with self.assertRaises(FetchError):c.get('https://example.com/v1/products')
        self.assertEqual(c.entries[0]['http_status'],429)
        self.assertEqual(c.entries[0]['retry_after_seconds'],90)

    def test_evidence_limit(self):
        c=EvidenceClient()
        for _ in range(510):c.record({'request':'GET'})
        self.assertEqual(len(c.entries),500);self.assertEqual(c.omitted,10)
