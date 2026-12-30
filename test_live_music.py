"""Самопроверка чистой логики (без PipeWire): фрагмент, маппинги, парсер pw-dump."""
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "live_music", Path(__file__).with_name("live-music.py"))
lm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lm)

SINK = "alsa_output.pci-0000_00_1f.3.analog-stereo"


class FragmentTests(unittest.TestCase):
    def setUp(self):
        self.frag = lm.build_fragment(SINK, [0.0] * 10, 25.0, 40.0)

    def test_ten_biquads_and_calf(self):
        self.assertEqual(self.frag.count("bq_peaking"), 10)
        self.assertIn("http://calf.sourceforge.net/plugins/Reverb", self.frag)
        self.assertIn('"amount" = 0.25', self.frag)
        self.assertIn('"room_size" = 2.0', self.frag)   # 40% -> 2.0

    def test_smart_target_and_chain_order(self):
        self.assertEqual(self.frag.count(f'node.name = "{SINK}"'), 2)
        self.assertIn('filter.smart.after = [ "live-music-reverb" ]', self.frag)
        self.assertIn('filter.smart.before = [ "live-music-eq" ]', self.frag)
        self.assertNotIn("node.target", self.frag)  # deprecated/игнорируется WP 0.5

    def test_links_serial(self):
        self.assertIn('{ output = "b1:Out" input = "b2:In" }', self.frag)
        self.assertIn('{ output = "b9:Out" input = "b10:In" }', self.frag)


class MappingTests(unittest.TestCase):
    def test_room_endpoints(self):
        self.assertEqual(lm.room_params(0), (0.0, 0.4))
        self.assertEqual(lm.room_params(100), (5.0, 6.0))
        self.assertAlmostEqual(lm.room_pct_from_decay(2.64), 40.0)

    def test_num(self):
        self.assertEqual(lm._num(3), "3.0")
        self.assertEqual(lm._num(-0.0), "0.0")
        self.assertEqual(lm._num(1.41), "1.41")


def fake_dump():
    """Минимальный pw-dump в реальных формах: Props — список {Имя: {value}}."""
    return [
        {"id": 41, "type": "PipeWire:Interface:Node",
         "info": {"props": {"node.name": lm.EQ_IN, "media.class": "Audio/Sink",
                            "filter.smart.target": {"node.name": SINK}},
                  "params": {"Props": [
                      {"b1:Gain": {"type": "Spa:Float", "value": 3.5}},
                      {"b2:Gain": {"type": "Spa:Float", "value": -2.0}}]}}},
        {"id": 42, "type": "PipeWire:Interface:Node",
         "info": {"props": {"node.name": lm.VERB_IN},
                  "params": {"Props": [{"verb:amount": {"value": 0.5}},
                                        {"verb:decay_time": {"value": 2.64}}]}}},
        {"id": 50, "type": "PipeWire:Interface:Port",
         "info": {"props": {"node.id": 41, "port.name": "playback_FL"}}},
        {"id": 60, "type": "PipeWire:Interface:Link",
         "info": {"output-node-id": 41, "input-node-id": 42,
                  "output-port-id": 50, "input-port-id": 51}},
    ]


class ParseDumpTests(unittest.TestCase):
    def setUp(self):
        self.parsed = lm.parse_dump(fake_dump())

    def test_nodes_and_controls(self):
        eq = self.parsed["nodes"][lm.EQ_IN]
        self.assertEqual(eq["id"], 41)
        self.assertEqual(lm.controls_of(eq)["b1:Gain"], 3.5)
        verb = self.parsed["nodes"][lm.VERB_IN]
        self.assertEqual(lm.controls_of(verb)["verb:decay_time"], 2.64)

    def test_smart_target(self):
        self.assertEqual(lm.smart_target_of(self.parsed["nodes"][lm.EQ_IN]), SINK)

    def test_link_names(self):
        self.assertEqual(len(self.parsed["links"]), 1)
        src, dst = self.parsed["links"][0]
        self.assertTrue(src.startswith(lm.EQ_IN + ":"), src)
        self.assertTrue(dst.startswith(lm.VERB_IN), dst)


if __name__ == "__main__":
    unittest.main()
