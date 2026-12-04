import unittest
from unittest.mock import Mock

from telegram_fila import EditRetries, apply_monitor, order


class EditTests(unittest.TestCase):
    def test_restarted_monitor_drains_pending_delivery_without_feed_event(self):
        # Exercise the same scheduling patch used to build the image.
        monitor = """def monitor(db,tg,chat):
    delivery_pending = False
    batch_size = 0
    retry = 0
    for now in range(100, 110):
        if (delivery_pending or retry) and now>=retry:
            delivery_pending = deliver(db,tg,chat)
"""
        deliver = Mock(side_effect=[True, False])
        namespace = {"deliver": deliver}
        exec(apply_monitor(monitor), namespace)
        namespace["monitor"]("banco", "telegram", "canal")
        self.assertEqual(deliver.call_count, 2)
        self.assertEqual(deliver.call_args_list[0], deliver.call_args_list[1])

    def test_retry_wakes_when_idle_and_isolated_by_message(self):
        queue = EditRetries()
        queue.defer(401, 100)
        self.assertFalse(queue.due(104))
        self.assertTrue(queue.due(105))
        self.assertTrue(queue.ready(402, 103))
        self.assertFalse(queue.ready(401, 103))
        queue.defer(401, 105)
        self.assertFalse(queue.due(114))
        for now in range(200, 801, 100):
            queue.defer(401, now)
        self.assertTrue(queue.ready(401, 860))
        queue.defer(401, 900, 120)
        self.assertFalse(queue.ready(401, 1019))
        queue.forget(401)
        self.assertFalse(queue.due(1500))

    def test_new_goals_and_alerts_before_old_edits(self):
        goals = [dict(msg=400, id=1),dict(msg=None,id=3),dict(msg=None,id=5)]
        alerts = [dict(msg=405,id=2,kind='red'),dict(msg=None,id=4,kind='red'),
                  dict(msg=None,id=6,kind='penalty')]
        self.assertEqual([r['id'] for r in order(goals,alerts)], [6,3,5,4,1,2])

    def test_expired_selection_is_removed(self):
        retries = EditRetries()
        retries.defer(42, 1)
        retries.retain({11, 21})
        self.assertFalse(retries.due(100))
