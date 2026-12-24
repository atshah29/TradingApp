"""Train and evaluate the application's binary FinBERT sentiment model."""

import argparse
import hashlib
import importlib.metadata
import json
import platform
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from datasets import Dataset
from sklearn.metrics import accuracy_score, balanced_accuracy_score, confusion_matrix, f1_score
from sklearn.model_selection import train_test_split
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    DataCollatorWithPadding,
    EarlyStoppingCallback,
    Trainer,
    TrainingArguments,
    set_seed,
)


BASE_MODEL = "ProsusAI/finbert"
BASE_REVISION = "0bc2ac10dda6929bcb1f77ccc43c7ec5c424f031"
LABELS = {0: "NEGATIVE", 1: "POSITIVE"}


def save_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def normalized(text):
    return text.astype(str).str.strip().str.casefold().str.replace(r"\s+", " ", regex=True)


def prepare_data(data_dir, seed=42):
    stock = pd.read_csv(data_dir / "stock_sentiment.csv", usecols=["Text", "Sentiment"])
    stock = stock.dropna(subset=["Text", "Sentiment"]).copy()
    stock["labels"] = stock.Sentiment.map({-1: 0, 0: 0, 1: 1})
    if stock.labels.isna().any():
        raise ValueError("Unknown stock labels; expected -1, 0, or 1.")
    news = pd.read_csv(data_dir / "all-data.csv", encoding="latin-1", header=None,
                       names=["sentiment", "Text"]).dropna()
    news["sentiment"] = news.sentiment.str.strip().str.lower()
    if not news.sentiment.isin(["positive", "negative", "neutral"]).all():
        raise ValueError("Unknown news labels.")
    news_keys = set(normalized(news.Text))
    news = news.loc[news.sentiment != "neutral"].copy()
    news["labels"] = news.sentiment.map({"negative": 0, "positive": 1})
    combined = pd.concat([stock[["Text", "labels"]], news[["Text", "labels"]]], ignore_index=True)
    combined["Text"] = combined.Text.astype(str).str.strip()
    combined["labels"] = combined.labels.astype(int)
    combined["text_key"] = normalized(combined.Text)
    combined = combined.loc[combined.text_key != ""].copy()
    if combined.groupby("text_key").labels.nunique().gt(1).any():
        raise ValueError("Duplicate text has conflicting labels.")
    combined = combined.drop_duplicates("text_key").reset_index(drop=True)
    stock = combined.loc[~combined.text_key.isin(news_keys)]
    if set(stock.labels) != {0, 1}:
        raise ValueError("Stock posts must contain both classes.")
    news = combined.loc[combined.text_key.isin(news_keys)]
    train, holdout = train_test_split(stock, test_size=0.30, stratify=stock.labels, random_state=seed)
    validation, test = train_test_split(holdout, test_size=0.50, stratify=holdout.labels, random_state=seed)
    splits = {"train_pool": pd.concat([train, news], ignore_index=True),
              "validation": validation.reset_index(drop=True), "test": test.reset_index(drop=True)}
    keys = [set(frame.text_key) for frame in splits.values()]
    if any(keys[i] & keys[j] for i in range(3) for j in range(i + 1, 3)):
        raise ValueError("Text overlap between splits.")
    if (keys[1] | keys[2]) & news_keys:
        raise ValueError("Financial PhraseBank examples entered evaluation.")
    return splits


def training_data(pool, seed):
    counts = pool.labels.value_counts().reindex([0, 1])
    if counts.isna().any() or (counts <= 0).any():
        raise ValueError("Training requires both classes.")
    weights = (len(pool) / (2 * counts)).tolist()
    return pool.sample(frac=1, random_state=seed).reset_index(drop=True), weights


def classification_metrics(prediction):
    logits, labels = prediction
    predicted = np.argmax(logits, axis=-1)
    return {"accuracy": float(accuracy_score(labels, predicted)),
            "balanced_accuracy": float(balanced_accuracy_score(labels, predicted)),
            "macro_f1": float(f1_score(labels, predicted, average="macro", zero_division=0))}


class WeightedTrainer(Trainer):
    def __init__(self, *args, class_weights=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.class_weights = class_weights
        self.model_accepts_loss_kwargs = False

    def compute_loss(self, model, inputs, return_outputs=False, num_items_in_batch=None):
        labels = inputs["labels"]
        outputs = model(**{key: value for key, value in inputs.items() if key != "labels"})
        losses = torch.nn.functional.cross_entropy(outputs.logits.float(), labels, reduction="none")
        if model.training and self.class_weights is not None:
            weights = torch.as_tensor(self.class_weights, device=labels.device, dtype=losses.dtype)
            losses = losses * weights[labels]
        loss = losses.mean()
        return (loss, outputs) if return_outputs else loss


def tokenize(frame, tokenizer, max_length):
    dataset = Dataset.from_pandas(frame[["Text", "labels"]], preserve_index=False)
    return dataset.map(lambda batch: tokenizer(batch["Text"], truncation=True, max_length=max_length),
                       batched=True, remove_columns=["Text"])


def training_args(args, directory):
    cuda = args.device == "cuda"
    bf16 = cuda and torch.cuda.is_bf16_supported()
    return TrainingArguments(
        output_dir=str(directory), use_cpu=not cuda, learning_rate=args.learning_rate,
        per_device_train_batch_size=args.batch_size, per_device_eval_batch_size=args.batch_size,
        gradient_accumulation_steps=args.grad_accum, num_train_epochs=args.epochs,
        lr_scheduler_type="cosine", warmup_ratio=0.1, weight_decay=0.01, optim="adamw_torch",
        eval_strategy="epoch", save_strategy="epoch", save_total_limit=2,
        load_best_model_at_end=True, metric_for_best_model="accuracy", greater_is_better=True,
        seed=args.seed, data_seed=args.seed, report_to="none", logging_steps=25,
        bf16=bf16, fp16=cuda and not bf16, dataloader_pin_memory=cuda,
        restore_callback_states_from_checkpoint=True,
    )


def latest_checkpoint(directory):
    complete = []
    for path in directory.glob("checkpoint-*"):
        step = path.name.removeprefix("checkpoint-")
        required = ["trainer_state.json", "model.safetensors", "optimizer.pt", "scheduler.pt", "rng_state.pth"]
        if step.isdigit() and all((path / name).is_file() for name in required):
            complete.append((int(step), path))
    return str(max(complete)[1]) if complete else None


def train(args):
    splits = prepare_data(args.data_dir, args.seed)
    config = {key: value for key, value in vars(args).items()
              if key not in {"command", "output", "data_dir", "prepare_only"}}
    config["source_sha256"] = sha256(Path(__file__))
    config["input_sha256"] = {name: sha256(args.data_dir / name)
                               for name in ["stock_sentiment.csv", "all-data.csv"]}
    config["splits"] = {name: {"rows": len(frame),
                               "labels": {str(k): int(v) for k, v in frame.labels.value_counts().items()}}
                        for name, frame in splits.items()}
    config_path = args.output / "configuration.json"
    if config_path.exists():
        if json.loads(config_path.read_text()) != config:
            raise ValueError("This output folder has different settings or data. Choose a new folder.")
    elif args.output.exists() and any(args.output.iterdir()):
        raise ValueError("Output folder is nonempty and has no configuration.json. Choose a new folder.")
    if not args.prepare_only and args.device == "cuda" and not torch.cuda.is_available():
        raise ValueError("No CUDA GPU. Select a GPU runtime or pass --device cpu.")
    args.output.mkdir(parents=True, exist_ok=True)
    save_json(config_path, config)
    for name, frame in splits.items():
        frame.to_csv(args.output / f"{name}.csv", index=False)
    print(json.dumps(config["splits"], indent=2), flush=True)
    if args.prepare_only:
        return
    result_path = args.output / "validation_results.json"
    if result_path.exists():
        if not (args.output / "model/model.safetensors").exists():
            raise ValueError("Completed training has no exported model.")
        print("Training is complete. Use the evaluate command to evaluate the saved model.", flush=True)
        return
    save_json(args.output / "environment.json", {
        "python": platform.python_version(),
        "gpu": torch.cuda.get_device_name(0) if args.device == "cuda" else "CPU",
        "packages": {name: importlib.metadata.version(name) for name in
                     ["torch", "transformers", "datasets", "accelerate", "numpy", "pandas", "scikit-learn"]},
    })
    set_seed(args.seed)
    pretrained = {"revision": args.revision} if args.base_model == BASE_MODEL else {}
    tokenizer = AutoTokenizer.from_pretrained(args.base_model, **pretrained)
    model = AutoModelForSequenceClassification.from_pretrained(
        args.base_model, num_labels=2, id2label=LABELS,
        label2id={name: index for index, name in LABELS.items()},
        ignore_mismatched_sizes=True, **pretrained)
    frame, weights = training_data(splits["train_pool"], args.seed)
    checkpoint_dir = args.output / "checkpoints"
    settings = training_args(args, checkpoint_dir)
    save_json(args.output / "training_arguments.json", settings.to_dict())
    trainer = WeightedTrainer(
        model=model, args=settings, class_weights=weights,
        train_dataset=tokenize(frame, tokenizer, args.max_length),
        eval_dataset=tokenize(splits["validation"], tokenizer, args.max_length),
        processing_class=tokenizer, data_collator=DataCollatorWithPadding(tokenizer),
        compute_metrics=classification_metrics,
        callbacks=[EarlyStoppingCallback(early_stopping_patience=args.patience)],
    )
    trained = trainer.train(resume_from_checkpoint=latest_checkpoint(checkpoint_dir))
    trainer.remove_callback(EarlyStoppingCallback)
    metrics = trainer.evaluate(metric_key_prefix="validation")
    trainer.save_model(str(args.output / "model"))
    tokenizer.save_pretrained(str(args.output / "model"))
    (args.output / "model/training_args.bin").unlink(missing_ok=True)
    save_json(args.output / "history.json", trainer.state.log_history)
    result = {"train_rows": len(frame), "class_weights": weights,
              "best_checkpoint": Path(trainer.state.best_model_checkpoint).name,
              "epochs_completed": trainer.state.epoch, "training": trained.metrics,
              "model_sha256": sha256(args.output / "model/model.safetensors"),
              "test_sha256": sha256(args.output / "test.csv"), **metrics}
    save_json(result_path, result)
    print(json.dumps(result, indent=2), flush=True)
    print("Model exported. Test evaluation is a separate command.", flush=True)


def evaluate(args):
    result_path = args.output / "test_results.json"
    if result_path.exists():
        print(result_path.read_text())
        return
    validation = json.loads((args.output / "validation_results.json").read_text())
    config = json.loads((args.output / "configuration.json").read_text())
    model_path = args.output / "model"
    if sha256(args.output / "test.csv") != validation["test_sha256"]:
        raise ValueError("Test data changed after training.")
    if sha256(model_path / "model.safetensors") != validation["model_sha256"]:
        raise ValueError("Exported model changed after training.")
    if args.device == "cuda" and not torch.cuda.is_available():
        raise ValueError("No CUDA GPU. Select a GPU runtime or pass --device cpu.")
    frame = pd.read_csv(args.output / "test.csv")
    tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(model_path, local_files_only=True)
    trainer = Trainer(model=model, processing_class=tokenizer,
                      args=TrainingArguments(output_dir=str(args.output / "evaluation"),
                          use_cpu=args.device == "cpu", per_device_eval_batch_size=8, report_to="none"),
                      data_collator=DataCollatorWithPadding(tokenizer), compute_metrics=classification_metrics)
    prediction = trainer.predict(tokenize(frame, tokenizer, config["max_length"]), metric_key_prefix="test")
    predicted = np.argmax(prediction.predictions, axis=-1)
    frame["prediction"] = predicted
    frame.to_csv(args.output / "test_predictions.csv", index=False)
    result = {**prediction.metrics,
              "correct": int((predicted == frame.labels.to_numpy()).sum()), "count": len(frame),
              "majority_accuracy": float(frame.labels.value_counts().max() / len(frame)),
              "confusion_matrix": confusion_matrix(frame.labels, predicted, labels=[0, 1]).tolist()}
    save_json(result_path, result)
    print(json.dumps(result, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    training = commands.add_parser("train")
    training.add_argument("--data-dir", type=Path, required=True)
    training.add_argument("--learning-rate", type=float, default=2e-5)
    training.add_argument("--seed", type=int, default=42)
    training.add_argument("--epochs", type=int, default=10)
    training.add_argument("--patience", type=int, default=3)
    training.add_argument("--batch-size", type=int, default=8)
    training.add_argument("--grad-accum", type=int, default=4)
    training.add_argument("--max-length", type=int, default=256)
    training.add_argument("--base-model", default=BASE_MODEL)
    training.add_argument("--revision", default=BASE_REVISION)
    training.add_argument("--prepare-only", action="store_true")
    test = commands.add_parser("evaluate")
    for command in [training, test]:
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    args = parser.parse_args()
    if args.command == "train":
        if any(value <= 0 for value in [args.epochs, args.patience, args.batch_size, args.grad_accum,
                                       args.max_length, args.learning_rate]):
            parser.error("Training sizes, patience, and learning rate must be positive.")
        train(args)
    else:
        evaluate(args)


if __name__ == "__main__":
    main()
