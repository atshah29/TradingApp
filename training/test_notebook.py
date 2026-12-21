import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd


NOTEBOOK = Path(__file__).with_name("finetune_finbert.ipynb")
cells = json.loads(NOTEBOOK.read_text(encoding="utf-8"))["cells"]
namespace = {}
exec("".join(next(cell["source"] for cell in cells if cell["id"] == "configuration")), namespace)
exec("".join(next(cell["source"] for cell in cells if cell["id"] == "data-functions")), namespace)
load_data = namespace["load_data"]
split_data = namespace["split_data"]
DEFAULT_LABEL_MAP = namespace["STOCK_LABEL_MAP"]


class DataPreparationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.stock_path = Path(self.directory.name) / "stock.csv"
        self.news_path = Path(self.directory.name) / "news.csv"

    def load(self, stock, news, mapping=None):
        pd.DataFrame(stock, columns=["Text", "Sentiment"]).to_csv(self.stock_path, index=False)
        pd.DataFrame(news, columns=["sentiment", "Text"]).to_csv(
            self.news_path, index=False, header=False, encoding="latin-1"
        )
        return load_data(self.stock_path, self.news_path, DEFAULT_LABEL_MAP if mapping is None else mapping)

    def test_removes_missing_neutral_and_duplicate_text(self):
        data = self.load(
            [("Profit rises", 1), (None, 0), ("  ", 1), ("Loss grows", 0)],
            [("positive", " PROFIT   RISES "), ("neutral", "Market opens"),
             ("negative", "Café sales fall")],
        )
        self.assertEqual(data["Text"].tolist(), ["Profit rises", "Loss grows", "Café sales fall"])
        self.assertEqual(data["labels"].tolist(), [1, 0, 0])

    def test_conflicting_labels_fail(self):
        with self.assertRaisesRegex(ValueError, "conflicting labels"):
            self.load([("Profit rises", 1)], [("negative", "profit rises")])

    def test_unknown_labels_fail(self):
        with self.assertRaisesRegex(ValueError, "Unknown stock labels"):
            self.load([("Loss grows", 2)], [("positive", "Profit rises")])
        with self.assertRaisesRegex(ValueError, "News labels"):
            self.load([("Loss grows", 0)], [("unknown", "Profit rises")])

    def test_explicit_negative_one_mapping(self):
        data = self.load(
            [("Loss grows", -1), ("Profit rises", 1)],
            [("neutral", "Market opens")], {-1: 0, 1: 1},
        )
        self.assertEqual(data["labels"].tolist(), [0, 1])

    def test_default_mapping_accepts_source_and_normalized_negatives(self):
        data = self.load(
            [("Loss grows", -1), ("Sales fall", 0), ("Profit rises", 1)],
            [("neutral", "Market opens")],
        )
        self.assertEqual(data["labels"].tolist(), [0, 0, 1])

    def test_requires_both_classes(self):
        with self.assertRaisesRegex(ValueError, "Both negative and positive"):
            self.load([("Profit rises", 1)], [("positive", "Sales rise")])

    def test_splits_are_disjoint_and_only_training_is_balanced(self):
        stock = [(f"positive example {i}", 1) for i in range(80)]
        stock += [(f"negative example {i}", 0) for i in range(40)]
        data = self.load(stock, [("neutral", "Market opens")])
        splits = split_data(data, 42)
        repeated = split_data(data, 42)
        self.assertEqual(splits["train"]["labels"].value_counts().to_dict(), {0: 28, 1: 28})
        seen = set()
        for name, frame in splits.items():
            pd.testing.assert_frame_equal(frame, repeated[name])
            keys = set(frame["text_key"])
            self.assertEqual(len(keys), len(frame))
            self.assertTrue(seen.isdisjoint(keys))
            seen.update(keys)
            if name != "train":
                self.assertEqual(frame["labels"].value_counts().to_dict(), {1: 12, 0: 6})


if __name__ == "__main__":
    unittest.main()
