import json
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ws_recuperacao as ws


class StreamTests(unittest.TestCase):
    def test_token_is_preferred_and_escaped(self):
        url, headers, body, ttl = ws.credentials(lambda: "x/y", "test-secret", 0)
        self.assertEqual((url, headers, body, ttl),
                         (ws.URL + "?wsToken=x%2Fy", {}, {"type": "auth", "token": "x/y"}, 0))

    def test_auth_fallback_without_another_rest_request(self):
        get_token = Mock(side_effect=ws.Rejected(503))
        with patch.object(ws.time, "monotonic", return_value=100):
            args = ws.credentials(get_token, "sample", 0)
            self.assertEqual(args, (ws.URL, {"Authorization": "Bearer sample"},
                                    {"type": "auth", "apiKey": "sample"}, 400))
            self.assertEqual(ws.credentials(get_token, "sample", 400), args)
        self.assertEqual(get_token.call_count, 1)

    def test_restrictions_and_retry_after_are_respected(self):
        for err in (ws.Rejected(401), ws.Rejected(403), ws.Rejected(429, 120), ws.Rejected(503, 70)):
            with self.assertRaises(ws.Rejected):
                ws.credentials(Mock(side_effect=err), "sample", 0)
            self.assertGreaterEqual(ws.pause(err, 5), err.retry)
        err = Exception()
        err.response = SimpleNamespace(status_code=429, headers={"Retry-After": "145"})
        self.assertGreaterEqual(ws.pause(err, 5), 145)
        self.assertGreaterEqual(ws.pause(ws.rejected({"error":{"code":"QUOTA_EXCEEDED","retryAfter":901}}),5), 901)
        self.assertEqual(ws.rejected({"error":{"category":"authentication","code":"AUTH_FAILED"}}).code,401)
        self.assertEqual(ws.rejected({"error":{"category":"rate_limit"}}).code,429)
        self.assertEqual(ws.rejected({"error":{"code":"UPSTREAM_UNAVAILABLE"}}).code,503)
        self.assertGreaterEqual(ws.pause(ws.Rejected(503),100), 25)
        self.assertLessEqual(ws.pause(ws.Rejected(503),100), 30)

    def test_subscription_limit_from_real_protocol(self):
        socket = Mock()
        socket.recv.side_effect = ['{"type":"connected"}','{"type":"auth_success","data":{"maxSubscriptions":25}}']
        self.assertEqual(ws.authenticate(socket, {"type":"auth","apiKey":"sample"}),25)
        self.assertEqual(json.loads(socket.send.call_args.args[0]), {"type":"auth","apiKey":"sample"})


    def test_next_socket_alternates_after_transient_handshake_failures(self):
        class Done(BaseException):
            pass

        def exercise(errors):
            stream = SimpleNamespace(lock=threading.Lock(), fixtures={"1": {}},
                                     get_token=Mock(return_value="sample-token"),
                                     inbox=Mock(), listen=Mock(side_effect=Done))
            ok = Mock()
            ok.recv.return_value = '{"type":"auth_success","data":{"maxSubscriptions":25}}'
            session = Mock()
            session.__enter__ = Mock(return_value=ok)
            session.__exit__ = Mock(return_value=False)
            connect = Mock(side_effect=[*errors, session])
            client = SimpleNamespace(connect=connect)
            with patch.dict(sys.modules, {"websockets.sync.client": client}), \
                    patch.object(ws.time, "sleep") as sleep, \
                    patch.object(ws.time, "monotonic", return_value=100), \
                    self.assertRaises(Done):
                ws.run(stream, "sample-key")
            return connect.call_args_list, sleep.call_args_list

        def rejected_handshake(code, retry=None):
            exc = Exception()
            exc.response = SimpleNamespace(status_code=code,
                                           headers={"Retry-After": str(retry)} if retry else {})
            return exc

        calls, sleeps = exercise([rejected_handshake(503), rejected_handshake(504)])
        self.assertEqual([call.args[0] for call in calls],
                         [ws.URL+"?wsToken=sample-token", ws.URL, ws.URL+"?wsToken=sample-token"])
        self.assertEqual(calls[1].kwargs["additional_headers"], {"Authorization": "Bearer sample-key"})
        self.assertTrue(all(call.args[0] > 0 for call in sleeps))
        for code, retry in [(401, 300), (403, 300), (429, 100), (503, 90)]:
            with self.subTest(code=code):
                calls, sleeps = exercise([rejected_handshake(code, retry)])
                self.assertEqual([call.args[0] for call in calls], [ws.URL+"?wsToken=sample-token"]*2)
                self.assertGreaterEqual(sleeps[0].args[0], retry)
