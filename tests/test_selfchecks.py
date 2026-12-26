"""Runs every service's own `python3 -m <service>.test_module` as part of the suite."""
import importlib
import unittest

SERVICES = ("tamper_localisation", "signature_verification", "ocr_validation", "anomaly_detection", "fusion", "ledger")


class SelfCheckTest(unittest.TestCase):
    def test_every_service(self):
        for service in SERVICES:
            with self.subTest(service):
                importlib.import_module(f"{service}.test_module").main()
