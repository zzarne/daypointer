# SPDX-FileCopyrightText: 2026 Arne Zellentin
# SPDX-License-Identifier: GPL-3.0-or-later
import unittest
from engine import Engine, Sample, decode, DEFAULT, TOGGLE


class Tests(unittest.TestCase):
    def setUp(self):
        self.log = []
        self.e = Engine(lambda *a: self.log.append(a))
        self.n = 0

    def send(self, mask=0, gyro=(0, 0, 0), touch=(0, 0), count=1,
             accel=(0., 0., 0.)):
        for _ in range(count):
            self.n += 1
            self.e.feed(Sample(self.n * 10 % 512, gyro, touch, mask, accel),
                        self.n / 100)

    def test_wire(self):
        # Independent concatenation, including unused pose, acceleration and status.
        bits = '101010101' + '01110' + '01'*39
        bits += '1'*13 + '1'+'0'*12 + '0'*12+'1'
        bits += '11000000' + '00100001' + '10101' + '01100110'
        s = decode(int(bits, 2).to_bytes(20, 'big'))
        self.assertEqual((s.tick, s.buttons, s.touch), (341, 21, (192, 33)))
        self.assertAlmostEqual(s.gyro[0], -2048/4095)
        self.assertAlmostEqual(s.gyro[1], -4096*2048/4095)
        self.assertAlmostEqual(s.gyro[2], 2048/4095)
        with self.assertRaises(ValueError):
            decode(bytes(19))
        for got, want in zip(s.accel, (-2731 * 8 / 4095, 2730 * 8 / 4095,
                                       -2731 * 8 / 4095)):
            self.assertAlmostEqual(got, want, places=12)

    def test_slide_once(self):
        self.send()
        self.send(8, count=60)
        self.send(16)
        self.assertEqual(self.log, [('KEY_PAGEDOWN (next slide)', True),
                                    ('KEY_PAGEDOWN (next slide)', False),
                                    ('KEY_PAGEUP (previous slide)', True),
                                    ('KEY_PAGEUP (previous slide)', False)])

    def test_presenter(self):
        self.e = Engine(lambda *a: self.log.append(a), clutch_gyro=True)
        self.send(count=42)
        self.send(0, (0, 50, 0), count=8)
        self.assertFalse(self.log)
        self.send(4, (0, 50, 0), count=2)
        self.assertEqual(self.log, [('move', (-12, 0))] * 2)
        self.send(0, (0, 50, 0))
        self.assertEqual(len(self.log), 2)

    def test_touch_presenter(self):
        self.e = Engine(lambda *a: self.log.append(a), clutch_gyro=True)
        self.send(count=42)
        self.send(0, touch=(30, 40))
        self.send(0, touch=(32, 38))
        self.assertEqual(self.log, [('move', (6, -6))])

    def test_pad_clutch_option(self):
        self.e = Engine(lambda *a: self.log.append(a), pad_clutch=True,
                        clutch_gyro=True)
        self.send(count=42)
        self.send(0, touch=(30, 40))
        self.send(0, touch=(32, 38))
        self.assertFalse(self.log)
        self.send(4, touch=(32, 38))
        self.send(4, touch=(34, 38))
        self.assertEqual(self.log, [('move', (6, 0))])

    def test_reset(self):
        self.e = Engine(lambda *a: self.log.append(a), clutch_gyro=True)
        self.send(count=42)
        self.assertTrue(self.e.ready)
        self.send(2, count=81)
        self.send()
        self.assertTrue(self.e.clutch_gyro)
        self.assertFalse(self.e.ready)
        self.send(count=40)
        self.assertTrue(self.e.ready)

    def test_cycle_and_clutch(self):
        self.send()
        self.send(2)
        self.send(count=49)
        self.assertIn(("cycle", True), self.log)
        self.send(0, (50, 0, 0))  # tick wraps from 510 to 8
        self.send(4, (50, 0, 0), count=3)
        self.assertEqual(self.log, [("cycle", True), ("move", (0, -12))])

    def test_bias(self):
        self.send(gyro=(30, 0, 0), count=50)
        self.assertFalse(self.e.ready)
        self.send(gyro=(3, 0, 0), count=40)
        self.send(4, gyro=(3, 0, 0), count=20)
        self.assertTrue(self.e.ready)
        self.assertFalse(self.log)

    def test_saved_bias(self):
        e = Engine(lambda *a: self.log.append(a), bias=[3., -2., 1.])
        self.assertTrue(e.ready)
        self.assertEqual(e.bias, [3., -2., 1.])

    def test_lenient_tolerance(self):
        e = Engine(lambda *a: self.log.append(a), tol=12)
        tick = 0
        for _ in range(42):
            tick = (tick + 10) % 512
            e.feed(Sample(tick, (8, 0, 0), (0, 0), 0), tick / 100)
        self.assertTrue(e.ready)

    def test_lost_packets(self):
        self.send(1)
        self.send()
        self.assertFalse(self.log)
        self.send(1)
        self.n += 80
        self.send(1)
        self.assertEqual(self.log, [('Left click', True), ('Left click', False)])

    def test_remap_shared(self):
        self.e.bindings = dict(DEFAULT, App="Left click")
        for m in [0, 1, 5, 4, 0]:
            self.send(m)
        self.assertEqual(self.log, [('Left click', True), ('Left click', False)])

    def test_clutch_upright(self):
        # Mouse mode: upside down is a held clutch -> gyro frozen.
        self.send(count=42)  # calibrate still
        self.e.clutch_upright = True
        self.send(0, (0, 50, 0), count=2, accel=(0., -1., 0.))
        self.assertFalse(self.log)
        self.e.clutch_upright = False
        # The frozen leg's clear_motion resets self.active; the first
        # upright sample only re-arms it.
        self.send(0, (0, 50, 0), count=3)
        self.assertEqual(self.log, [("move", (-12, 0))] * 2)
        # Presenter mode: upside down is a held clutch -> gyro moves.
        self.e = Engine(lambda *a: self.log.append(a), clutch_gyro=True)
        self.send(count=42)
        self.e.clutch_upright = True
        self.log.clear()
        self.send(0, (0, 50, 0), count=2, accel=(0., -1., 0.))
        self.assertEqual(self.log, [("move", (-12, 0))] * 2)

    def test_toggle_config(self):
        self.e.bindings = dict(DEFAULT, Pad=TOGGLE)
        self.send(0)  # arm
        self.send(1)
        self.send(0)
        self.assertEqual(self.log, [("toggle", True)])

    def test_upside(self):
        self.e.bindings = dict(DEFAULT, Upside="Left click")
        self.send()
        self.send(accel=(0., -1., 0.))
        self.send(accel=(0., 0., 1.))
        self.assertEqual(self.log, [('Left click', True), ('Left click', False)])

    def test_combo(self):
        self.e.bindings = dict(DEFAULT, Pad="Off", **{"Volume +": "Off"})
        self.e.combos = {0b010001: "Right click"}
        self.send()
        self.send(1)  # Pad alone: both individual bindings are Off
        self.send(17)  # + Volume +: combo matches
        self.send(1)
        self.assertEqual(self.log, [('Right click', True), ('Right click', False)])

    def test_combo_specificity(self):
        self.e.bindings = dict(DEFAULT, Pad="Off", **{"Volume +": "Off"})
        self.e.combos = {0b000001: "Left click", 0b010001: "Right click"}
        self.send()
        self.send(1)  # Pad alone: the 1-bit combo
        self.send(17)  # Both held: the 2-bit combo wins
        self.send(1)  # Back to the 1-bit combo
        self.send(0)
        self.assertEqual(self.log, [('Left click', True), ('Left click', False),
                                    ('Right click', True), ('Right click', False),
                                    ('Left click', True), ('Left click', False)])

    def test_combo_precedence(self):
        self.e.bindings = dict(DEFAULT, **{"Volume +": "Off"})
        self.e.combos = {0b010001: "Right click"}
        self.send()
        self.send(1)  # Pad alone: its individual binding fires
        self.send(17)  # Combo wins and suppresses the covered Left click
        self.send(1)  # Combo gone: individual resumes
        self.send(0)
        self.assertEqual(self.log, [('Left click', True), ('Left click', False),
                                    ('Right click', True), ('Right click', False),
                                    ('Left click', True), ('Left click', False)])

    def test_upside_unbound(self):
        self.send()
        self.send(accel=(0., -1., 0.))  # virtual bit pressed, no Upside binding
        self.send(0, accel=(0., -1., 0.))
        self.assertFalse(self.log)

    def test_touch(self):
        self.e = Engine(lambda *a: self.log.append(a), clutch_gyro=True)
        self.send()
        self.send(4, touch=(30, 40))
        self.send(4, touch=(32, 38))
        self.send(4)
        self.send(4, touch=(100, 100))
        self.assertEqual(self.log, [('move', (6, -6))])
