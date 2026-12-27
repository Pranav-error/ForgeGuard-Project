"""Random inputs against rules that must always hold (seeded, so a failure repeats)."""
import random
import string
import unittest

from fusion import score
from ledger import GENESIS_HASH, hash_record, make_block, verify_links
from ocr_validation import arithmetic, fields


class Properties(unittest.TestCase):
    def test_extraction_never_crashes(self):
        rng = random.Random(1)
        words = ["total", "net", "tax", "gst", "amount", "rs.", "(", ")", "@", "%", ":", "-", ",", ".", "1", "00", "/", "\n", " ", "₹"]
        for _ in range(3000):
            text = "".join(rng.choice(words + list(string.printable)) for _ in range(rng.randint(0, 60)))
            for doc_type in ("identity", "certificate", "invoice", "legal", "other"):
                got = fields.extract_fields(text, doc_type)
                self.assertIn(arithmetic.check(got), (True, False, None), text)

    def test_long_hostile_text_is_fast(self):
        for text in ("total" + " " * 20000 + "x", "total (" * 5000, "total amount " * 5000, "1/" * 20000, "A" * 50000):
            fields.extract_fields(text, "invoice")
            fields.extract_fields(text, "identity")

    def test_every_correct_sum_passes(self):
        rng = random.Random(2)
        for _ in range(3000):
            net, tax = rng.randrange(0, 10**9), rng.randrange(0, 10**8)  # paise
            text = f"Net: {net / 100:,.2f}\nTax: {tax / 100:,.2f}\nTotal: {(net + tax) / 100:,.2f}"
            got = fields.extract_fields(text, "invoice")
            self.assertTrue(arithmetic.check(got), text)
            wrong = dict(got, total=f"{(net + tax) / 100 + 2:.2f}")
            self.assertFalse(arithmetic.check(wrong), text)

    def test_fusion_stays_in_range_and_never_passes_a_failed_check(self):
        rng = random.Random(3)
        maybe = lambda value: value if rng.random() < 0.8 else None  # noqa: E731
        for _ in range(20000):
            sig = maybe({"similarity": rng.uniform(-1, 1), "decision": rng.choice(["genuine", "forged"])})
            tam = maybe({"score": rng.randint(0, 100), "regions": rng.choice([[], [1]])})
            ocr = maybe({"ocr_sub_score": rng.randint(0, 100), "arithmetic_ok": rng.choice([True, False, None])})
            ano = maybe({"score": rng.randint(0, 100)})
            got = score(sig, tam, ocr, ano)
            if got["score"] is not None:
                self.assertIn(got["score"], range(101))
            if None in (sig, tam, ocr, ano) or (sig or {}).get("decision") == "forged" or (tam or {}).get("regions") \
                    or (ocr or {}).get("arithmetic_ok") is False:
                self.assertNotEqual(got["label"], "Genuine", (sig, tam, ocr, ano))

    def test_any_change_to_a_chain_is_found(self):
        rng = random.Random(4)
        for _ in range(500):
            chain, prev = [], GENESIS_HASH
            for i in range(rng.randint(2, 8)):
                chain.append(make_block(i, f"d{i}", f"v{i}", f"h{i}", prev, "now", hash_record({"i": i})))
                prev = chain[-1].block_hash
            victim = rng.randrange(len(chain) - 1)
            what = rng.choice(["remove", "swap", "document_hash", "record_hash", "created_at", "verification_id"])
            if what == "remove":
                del chain[victim]
            elif what == "swap":
                chain[victim], chain[victim + 1] = chain[victim + 1], chain[victim]
            else:
                setattr(chain[victim], what, "changed")
            self.assertFalse(verify_links(chain)[0], what)
