#!/usr/bin/env python3
"""Behavioral parity tests for the bounded asynchronous export queue."""

import sys
import unittest
from pathlib import Path


BLENDER_ROOT = Path(__file__).resolve().parents[1] / "blender"
sys.path.insert(0, str(BLENDER_ROOT))

from noisemaker_blender.runtime.frame_export import FrameExportQueue


class FakeAdapter:
    def __init__(self):
        self.events = []
        self.slots = []
        self.create_error_at = None
        self.destroy_error_at = None
        self.begin_error_for = None
        self.poll_error_for = None

    def create_slot(self, index, descriptor):
        self.events.append(("create", index, descriptor))
        if index == self.create_error_at:
            raise RuntimeError("create failed")
        slot = {"index": index, "ready": False, "texture": None}
        self.slots.append(slot)
        return slot

    def begin(self, slot, texture_id, timestamp):
        self.events.append(("begin", slot["index"], texture_id, timestamp))
        if texture_id == self.begin_error_for:
            raise RuntimeError("begin failed")
        slot["texture"] = texture_id

    def poll(self, slot):
        self.events.append(("poll", slot["index"]))
        if slot["texture"] == self.poll_error_for:
            raise RuntimeError("poll failed")
        return slot["ready"]

    def read(self, slot):
        self.events.append(("read", slot["index"]))
        return {"data": slot["texture"], "row_stride": 4}

    def destroy_slot(self, slot):
        self.events.append(("destroy", slot["index"]))
        if slot["index"] == self.destroy_error_at:
            raise RuntimeError("destroy failed")


class FrameExportQueueTests(unittest.TestCase):
    def test_validates_adapter_and_bounded_slot_count(self):
        for malformed in (None, object()):
            with self.subTest(malformed=malformed):
                with self.assertRaises(TypeError):
                    FrameExportQueue(malformed)
        adapter = FakeAdapter()
        for slots in (True, 1, 9, 2.5):
            with self.subTest(slots=slots):
                with self.assertRaises(ValueError):
                    FrameExportQueue(adapter, slots=slots)
        FrameExportQueue(adapter, slots=2)

    def test_accepts_a_falsey_conforming_adapter(self):
        class FalseyAdapter(FakeAdapter):
            def __bool__(self):
                return False

        adapter = FalseyAdapter()

        queue = FrameExportQueue(adapter, slots=2)
        queue.configure({"width": 1})

        self.assertTrue(queue.available)

    def test_reconfigures_slots_and_rolls_back_partial_allocation(self):
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        stats = queue.stats
        first = {"width": 2}
        second = {"width": 3}

        queue.configure(first)
        queue.configure(second)

        self.assertIs(queue.stats, stats)
        self.assertEqual(adapter.events[:6], [
            ("create", 0, first),
            ("create", 1, first),
            ("destroy", 0),
            ("destroy", 1),
            ("create", 0, second),
            ("create", 1, second),
        ])

        adapter.create_error_at = 1
        with self.assertRaisesRegex(RuntimeError, "create failed"):
            queue.configure({"width": 4})
        self.assertFalse(queue.available)
        self.assertEqual(adapter.events[-2:], [
            ("create", 1, {"width": 4}),
            ("destroy", 0),
        ])

    def test_configure_destroys_slot_returned_after_reentrant_close(self):
        class ClosingAdapter(FakeAdapter):
            def create_slot(self, index, descriptor):
                slot = super().create_slot(index, descriptor)
                queue.close()
                return slot

        adapter = ClosingAdapter()
        queue = FrameExportQueue(adapter, slots=2)

        queue.configure({"width": 4})

        self.assertEqual([event[:2] for event in adapter.events],
                         [("create", 0), ("destroy", 0)])
        self.assertIsNone(queue.adapter)
        self.assertFalse(queue.available)

    def test_reconfigure_stops_when_slot_destruction_closes_queue(self):
        class ClosingAdapter(FakeAdapter):
            def destroy_slot(self, slot):
                super().destroy_slot(slot)
                queue.close()

        adapter = ClosingAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        queue.configure({"width": 4})

        queue.configure({"width": 8})

        self.assertEqual([event for event in adapter.events if event[0] == "create"],
                         [("create", 0, {"width": 4}), ("create", 1, {"width": 4})])
        self.assertEqual([event for event in adapter.events if event[0] == "destroy"],
                         [("destroy", 0), ("destroy", 1)])
        self.assertIsNone(queue.adapter)

    def test_enqueue_does_not_accept_frame_after_reentrant_close(self):
        class ClosingAdapter(FakeAdapter):
            def begin(self, slot, texture_id, timestamp):
                super().begin(slot, texture_id, timestamp)
                queue.close()

        adapter = ClosingAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        queue.configure({"width": 4})

        self.assertFalse(queue.enqueue("o0", 1, lambda *_: None))

        self.assertEqual(queue.stats, {
            "accepted": 0, "dropped": 1, "completed": 0, "failed": 0,
        })
        self.assertIsNone(queue.adapter)

    def test_enqueue_reports_failure_when_begin_reentrantly_reconfigures(self):
        # configure() inside begin() releases the in-flight record and destroys
        # its slot, so the frame can never be read; reporting success would
        # promise a callback that never runs.
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        queue.configure({"width": 1})
        delivered = []
        original_begin = adapter.begin

        def reconfiguring_begin(slot, texture_id, timestamp):
            original_begin(slot, texture_id, timestamp)
            adapter.begin = original_begin
            queue.configure({"width": 2})

        adapter.begin = reconfiguring_begin

        self.assertFalse(queue.enqueue("orphaned", 1, lambda *frame: delivered.append(frame)))
        self.assertEqual(queue.stats, {
            "accepted": 0, "dropped": 1, "completed": 0, "failed": 0,
        })

        for slot in adapter.slots:
            slot["ready"] = True
        queue.poll()

        self.assertEqual(delivered, [])
        self.assertEqual(queue.stats, {
            "accepted": 0, "dropped": 1, "completed": 0, "failed": 0,
        })
        self.assertTrue(queue.available)

    def test_poll_stops_when_adapter_poll_reentrantly_closes_queue(self):
        class ClosingAdapter(FakeAdapter):
            def poll(self, slot):
                super().poll(slot)
                queue.close()
                return True

        adapter = ClosingAdapter()
        errors = []
        queue = FrameExportQueue(adapter, slots=2, on_error=errors.append)
        queue.configure({"width": 4})
        queue.enqueue("o0", 1, lambda *_: None)

        queue.poll()

        self.assertEqual(errors, [])
        self.assertEqual(queue.stats, {
            "accepted": 1, "dropped": 1, "completed": 0, "failed": 0,
        })
        self.assertFalse(any(event[0] == "read" for event in adapter.events))

    def test_poll_stops_when_adapter_read_reentrantly_closes_queue(self):
        class ClosingAdapter(FakeAdapter):
            def poll(self, slot):
                return True

            def read(self, slot):
                frame = super().read(slot)
                queue.close()
                return frame

        adapter = ClosingAdapter()
        errors = []
        delivered = []
        queue = FrameExportQueue(adapter, slots=2, on_error=errors.append)
        queue.configure({"width": 4})
        queue.enqueue("o0", 1, lambda *frame: delivered.append(frame))

        queue.poll()

        self.assertEqual(errors, [])
        self.assertEqual(delivered, [])
        self.assertEqual(queue.stats, {
            "accepted": 1, "dropped": 1, "completed": 0, "failed": 0,
        })

    def test_poll_stops_after_on_frame_reentrantly_closes_queue(self):
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        queue.configure({"width": 4})
        delivered = []

        def close_on_frame(frame, timestamp, context):
            delivered.append(frame)
            queue.close()

        queue.enqueue("first", 1, close_on_frame)
        queue.enqueue("second", 2, lambda *frame: delivered.append(frame))
        adapter.slots[0]["ready"] = True
        adapter.slots[1]["ready"] = True

        queue.poll()

        self.assertEqual(len(delivered), 1)
        self.assertEqual(queue.stats, {
            "accepted": 2, "dropped": 1, "completed": 1, "failed": 0,
        })
        self.assertEqual([event for event in adapter.events if event[0] == "poll"],
                         [("poll", 0)])

    def test_drops_on_saturation_preserves_context_and_reuses_completed_slot(self):
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        completed = []
        queue.configure({"width": 1})

        self.assertTrue(queue.enqueue("a", 10, lambda frame, timestamp, context:
                                      completed.append((frame, timestamp, context)), "ctx-a"))
        self.assertTrue(queue.enqueue("b", 11, lambda *_: None, "ctx-b"))
        self.assertFalse(queue.enqueue("dropped", 12, lambda *_: None))
        self.assertFalse(queue.available)

        queue.poll()
        self.assertEqual(completed, [])
        adapter.slots[0]["ready"] = True
        queue.poll()

        self.assertEqual(completed, [({"data": "a", "row_stride": 4}, 10, "ctx-a")])
        self.assertTrue(queue.available)
        self.assertTrue(queue.enqueue("replacement", 13, lambda *_: None))
        self.assertEqual(queue.stats, {
            "accepted": 3,
            "dropped": 1,
            "completed": 1,
            "failed": 0,
        })

    def test_isolates_begin_poll_and_callback_failures(self):
        errors = []
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2, on_error=lambda error: errors.append(str(error)))
        queue.configure({"width": 1})

        adapter.begin_error_for = "bad-begin"
        self.assertFalse(queue.enqueue("bad-begin", 1, lambda *_: None))
        adapter.begin_error_for = None
        adapter.poll_error_for = "bad-poll"
        self.assertTrue(queue.enqueue("bad-poll", 2, lambda *_: None))
        self.assertTrue(queue.enqueue("callback", 3, lambda *_: (_ for _ in ()).throw(
            RuntimeError("callback failed"))))
        adapter.slots[1]["ready"] = True

        queue.poll()

        self.assertEqual(errors, ["begin failed", "poll failed", "callback failed"])
        self.assertEqual(queue.stats, {
            "accepted": 2,
            "dropped": 0,
            "completed": 0,
            "failed": 3,
        })
        self.assertTrue(queue.available)

    def test_reconfiguration_drops_pending_accepted_frames_before_replacing_slots(self):
        adapter = FakeAdapter()
        queue = FrameExportQueue(adapter, slots=2)
        queue.configure({"width": 4, "height": 4})
        queue.enqueue("completed", 10, lambda *_: None)
        canceled_delivered = []
        queue.enqueue("canceled", 20, lambda *_: canceled_delivered.append(True))
        adapter.slots[0]["ready"] = True
        queue.poll()

        queue.configure({"width": 8, "height": 8})

        self.assertEqual(canceled_delivered, [])
        self.assertEqual(queue.stats, {
            "accepted": 2,
            "dropped": 1,
            "completed": 1,
            "failed": 0,
        })
        self.assertEqual(queue.stats["accepted"],
            queue.stats["completed"] + queue.stats["failed"] + queue.stats["dropped"])
        self.assertTrue(queue.available)
        self.assertTrue(queue.enqueue("replacement", 30, lambda *_: None))

    def test_close_destroys_once_or_abandons_slots_after_backend_loss(self):
        normal_adapter = FakeAdapter()
        normal = FrameExportQueue(normal_adapter, slots=2)
        normal.configure({"width": 1})
        normal.enqueue("pending1", 1, lambda *_: None)
        normal.enqueue("pending2", 2, lambda *_: None)
        normal.close()
        normal.close()
        self.assertEqual([event for event in normal_adapter.events if event[0] == "destroy"], [
            ("destroy", 0),
            ("destroy", 1),
        ])
        self.assertEqual(normal.stats, {
            "accepted": 2,
            "dropped": 2,
            "completed": 0,
            "failed": 0,
        })
        self.assertFalse(normal.enqueue("late", 3, lambda *_: None))
        self.assertEqual(normal.stats, {
            "accepted": 2,
            "dropped": 3,
            "completed": 0,
            "failed": 0,
        })

        lost_adapter = FakeAdapter()
        lost = FrameExportQueue(lost_adapter, slots=2)
        lost.configure({"width": 1})
        lost.enqueue("pending-lost", 1, lambda *_: None)
        lost.close({"backend_lost": True})
        self.assertEqual([event for event in lost_adapter.events if event[0] == "destroy"], [])
        self.assertIsNone(lost.adapter)
        self.assertEqual(lost.stats, {
            "accepted": 1,
            "dropped": 1,
            "completed": 0,
            "failed": 0,
        })

        # Verify camelCase backendLost option works equivalently
        lost_camel_adapter = FakeAdapter()
        lost_camel = FrameExportQueue(lost_camel_adapter, slots=2)
        lost_camel.configure({"width": 1})
        lost_camel.enqueue("pending-lost-camel", 1, lambda *_: None)
        lost_camel.close({"backendLost": True})
        self.assertEqual([event for event in lost_camel_adapter.events if event[0] == "destroy"], [])
        self.assertIsNone(lost_camel.adapter)
        self.assertEqual(lost_camel.stats, {
            "accepted": 1,
            "dropped": 1,
            "completed": 0,
            "failed": 0,
        })

    def test_close_destruction_failure_still_drops_pending_frames_and_marks_closed(self):
        adapter = FakeAdapter()
        adapter.destroy_error_at = 0
        queue = FrameExportQueue(adapter, slots=2)
        queue.configure({"width": 1})
        queue.enqueue("pending0", 1, lambda *_: None)
        queue.enqueue("pending1", 2, lambda *_: None)

        with self.assertRaisesRegex(RuntimeError, "destroy failed"):
            queue.close()

        # Both slots attempted destruction despite slot 0 failing
        self.assertEqual([event for event in adapter.events if event[0] == "destroy"], [
            ("destroy", 0),
            ("destroy", 1),
        ])
        # Both pending frames are marked dropped despite destroy failure
        self.assertEqual(queue.stats, {
            "accepted": 2,
            "dropped": 2,
            "completed": 0,
            "failed": 0,
        })
        # Adapter reference is cleared and queue is no longer available
        self.assertIsNone(queue.adapter)
        self.assertFalse(queue.available)
        # Calling close again is an idempotent no-op (no further destroy attempts, does not raise)
        queue.close()
        self.assertEqual([event for event in adapter.events if event[0] == "destroy"], [
            ("destroy", 0),
            ("destroy", 1),
        ])


if __name__ == "__main__":
    unittest.main()
