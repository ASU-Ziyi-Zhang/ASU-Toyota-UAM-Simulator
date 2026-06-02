import math
import unittest

from uam_sim.channel_diagnostics import fspl_db, path_loss_3gpp_los_db


class ChannelDiagnosticsTests(unittest.TestCase):
    def test_path_loss_uses_requested_3gpp_los_formula(self):
        distance_m = 1_000.0
        frequency_mhz = 5_000.0
        expected = 28.0 + 22.0 * math.log10(distance_m) + 20.0 * math.log10(frequency_mhz / 1000.0)
        self.assertAlmostEqual(path_loss_3gpp_los_db(distance_m, frequency_mhz), expected)
        self.assertAlmostEqual(fspl_db(distance_m, frequency_mhz), expected)


if __name__ == "__main__":
    unittest.main()
