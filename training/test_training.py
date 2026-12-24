from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np
import pandas as pd
import torch
from transformers import BertConfig, BertForSequenceClassification, TrainingArguments

from train_finbert import WeightedTrainer, latest_checkpoint, prepare_data, training_data


class DataPreparationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.stock = [(f"Stock positive {i}", 1) for i in range(80)]
        self.stock += [(f"Stock negative {i}", -1) for i in range(40)]
        self.news = [("positive", "Stock positive 0"), ("negative", "News loss"),
                     ("positive", "News profit"), ("neutral", "Stock positive 1")]

    def prepare(self):
        pd.DataFrame(self.stock, columns=["Text", "Sentiment"]).to_csv(self.path / "stock_sentiment.csv", index=False)
        pd.DataFrame(self.news).to_csv(self.path / "all-data.csv", index=False, header=False)
        return prepare_data(self.path)

    def test_split_excludes_news_and_duplicate_texts_from_holdouts(self):
        self.stock.append((" STOCK   POSITIVE 3 ", 1))
        splits = self.prepare()
        repeated = self.prepare()
        seen = set()
        news_keys = {text.casefold() for _, text in self.news}
        for name, frame in splits.items():
            pd.testing.assert_frame_equal(frame, repeated[name])
            keys = set(frame.text_key)
            self.assertEqual(len(keys), len(frame))
            self.assertFalse(seen & keys)
            seen.update(keys)
            if name != "train_pool":
                self.assertFalse(keys & news_keys)

    def test_conflicts_and_unknown_labels_fail(self):
        self.news.append(("negative", "Stock positive 2"))
        with self.assertRaisesRegex(ValueError, "conflicting labels"):
            self.prepare()
        self.stock.append(("Unknown", 2))
        with self.assertRaisesRegex(ValueError, "Unknown stock labels"):
            self.prepare()

    def test_weights_preserve_examples_and_equalize_class_contribution(self):
        pool = self.prepare()["train_pool"]
        full, weights = training_data(pool, 42)
        self.assertEqual(set(full.text_key), set(pool.text_key))
        counts = full.labels.value_counts().reindex([0, 1]).to_numpy()
        np.testing.assert_allclose(counts * weights, [len(pool) / 2] * 2)

    def test_drops_blank_and_missing_text_and_neutral_news(self):
        self.stock.extend([(None, 1), ("  ", -1)])
        self.news.append(("neutral", "Market opens"))
        splits = self.prepare()
        for frame in splits.values():
            self.assertTrue(frame.Text.notna().all())
            self.assertFalse(frame.text_key.isin(["", "market opens"]).any())

    def test_unknown_news_label_fails(self):
        self.news.append(("unknown", "Market opens"))
        with self.assertRaisesRegex(ValueError, "Unknown news labels"):
            self.prepare()

    def test_source_and_normalized_negative_labels_agree(self):
        first = self.prepare()
        self.stock = [(text, 0 if label == -1 else label) for text, label in self.stock]
        for name, frame in self.prepare().items():
            pd.testing.assert_frame_equal(first[name], frame)

    def test_resume_ignores_incomplete_newer_checkpoint(self):
        complete = self.path / "checkpoint-10"
        complete.mkdir()
        for name in ["trainer_state.json", "model.safetensors", "optimizer.pt", "scheduler.pt", "rng_state.pth"]:
            (complete / name).touch()
        partial = self.path / "checkpoint-20"
        partial.mkdir()
        (partial / "model.safetensors").touch()
        self.assertEqual(latest_checkpoint(self.path), str(complete))


class WeightedLossTests(unittest.TestCase):
    def test_weighted_training_and_unweighted_validation_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            model = BertForSequenceClassification(BertConfig(
                vocab_size=10, hidden_size=8, num_hidden_layers=1,
                num_attention_heads=2, intermediate_size=16, num_labels=2))
            trainer = WeightedTrainer(model=model, class_weights=[2.0, 2 / 3],
                args=TrainingArguments(output_dir=directory, use_cpu=True, report_to="none"))
            logits = torch.tensor([[1., 0.], [0., 1.], [1., 0.], [0., 1.]], requires_grad=True)
            labels = torch.tensor([0, 1, 1, 1])

            class FixedModel(torch.nn.Module):
                def forward(self, rows):
                    return SimpleNamespace(logits=logits[rows])

            fixed = FixedModel()
            inputs = {"rows": torch.arange(4), "labels": labels}
            raw = torch.nn.functional.cross_entropy(logits, labels, reduction="none")
            loss = trainer.compute_loss(fixed, inputs)
            expected = (raw * torch.tensor([2., 2 / 3, 2 / 3, 2 / 3])).mean()
            torch.testing.assert_close(loss, expected)
            full_gradient, = torch.autograd.grad(loss, logits, retain_graph=True)
            microbatch_loss = sum(trainer.compute_loss(fixed, {"rows": rows, "labels": labels[rows]}) / 2
                                 for rows in [torch.arange(2), torch.arange(2, 4)])
            microbatch_gradient, = torch.autograd.grad(microbatch_loss, logits)
            torch.testing.assert_close(full_gradient, microbatch_gradient)
            self.assertIn("labels", inputs)
            fixed.eval()
            torch.testing.assert_close(trainer.compute_loss(fixed, inputs), raw.mean())


if __name__ == "__main__":
    unittest.main()
