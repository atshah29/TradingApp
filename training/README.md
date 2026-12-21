# FinBERT training

[finetune_finbert.ipynb](finetune_finbert.ipynb) fine-tunes `ProsusAI/finbert` for two labels: `0 = NEGATIVE`, `1 = POSITIVE`. The application's sentiment script expects those names. Neutral examples are excluded from training; the app's aggregate `Neutral` result is a tie between positive and negative predictions.

The notebook was reconstructed from the author's original Colab text export. It retains the visible model and training settings, removes installation/uninstallation loops and printed output, and adds explicit input checks, test evaluation, and model export. Some lines in the supplied export were clipped, including tokenization arguments. The cleaned version explicitly uses a configurable maximum length of 256 tokens and dynamic padding; that length is a new default, not a recovered historical setting.

## Run

From the repository root, with Python 3.11 or 3.12:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r training/requirements.txt
mkdir -p training/data
python -m notebook training/finetune_finbert.ipynb
```

Supply these files yourself; the original datasets and their exact source versions were not included in the export:

| File | Format |
| --- | --- |
| `training/data/stock_sentiment.csv` | Header row with `Text` and `Sentiment`; labels `0` (negative) and `1` (positive) |
| `training/data/all-data.csv` | No header, Latin-1 encoding, two columns in order: sentiment (`negative`, `neutral`, `positive`), text |

If your stock CSV encodes negative sentiment as `-1`, change `STOCK_LABEL_MAP` in the configuration cell to `{-1: 0, 1: 1}` after checking the dataset's label definitions. Unknown labels raise an error instead of silently dropping a class. Use datasets you have permission to use; no dataset download or redistribution is included here.

Run the notebook cells in order. For Colab, install the same requirements, upload the two CSVs, and set `DATA_DIR` to their location. A CUDA GPU is recommended for the full run. The initial model/tokenizer download needs internet access. Weights & Biases reporting is disabled by default, so no W&B account or API key is required.

The model starts with a newly initialized two-class classifier in place of FinBERT's three-class head. A warning about the classifier weight sizes is expected. Training selects the checkpoint with the highest validation accuracy, then evaluates that checkpoint on the test split once.

Results go under `training/outputs/finbert/` by default:

- `checkpoints/`: training checkpoints and Trainer metrics.
- `model/`: exported weights, configuration, and tokenizer.
- `results.json`: validation/test metrics, split counts, and run configuration.
- `environment.json`: installed package versions for that run.

Choose a fresh `RUN_DIR` for another run. The notebook refuses to reuse a nonempty output directory and never writes into the application's existing model directory. After reviewing the results, copy the contents of the exported `model/` directory into `models/finetuned-finbert-2/` to use it in the app. Keep a copy of any existing model you want to retain.

Raw data, generated output, model weights, notebook checkpoints, and W&B logs are ignored by Git. Before committing an edited notebook, clear all cell outputs; do not paste tokens or login output into cells.

## Data preparation

The cleaned workflow drops missing/blank text, validates labels, and combines the two input files. It removes duplicate texts using case folding and collapsed whitespace for comparison; conflicting labels for the same normalized text stop the run so they can be reviewed. Original text is retained for tokenization.

It then creates stratified 70%/15%/15% train/validation/test splits with seed 42. Only the training split is balanced, sampling each class down to the smaller class size **without replacement**. Validation and test retain their class distributions. Assertions check that normalized texts do not overlap across splits. This prevents exact normalized duplicates from crossing splits; it does not detect paraphrases or establish independence between related market events.

These changes mean a new run has different split sizes and results from the historical experiment. Evaluate new runs separately instead of copying the historical accuracy into their results.

To check data preparation without downloading or training a model:

```sh
python -m unittest discover -s training -p 'test_*.py' -v
```

## Historical result

Source: the author's supplied training output for W&B run [`finetune-sentiment-balanced` / `je4sth3k`](https://wandb.ai/atshah-nc-state-university/huggingface/runs/je4sth3k), dated July 26, 2025 by its run directory. The table below is transcribed from that output; it is not a new execution of the cleaned notebook. Access to the linked run may require its owner's permissions.

The best logged validation accuracy is **0.872079 (87.21%) at step 700**, on 813 validation examples. The supplied output contains no held-out test accuracy.

| Step | Training loss | Validation loss | Validation accuracy |
| --- | --- | --- | --- |
| 100 | Not logged | 0.449979 | 0.789668 |
| 200 | Not logged | 0.370979 | 0.830258 |
| 300 | Not logged | 0.416550 | 0.853629 |
| 400 | Not logged | 0.594730 | 0.868389 |
| 500 | 0.262600 | 0.689030 | 0.863469 |
| 600 | 0.262600 | 0.703952 | 0.867159 |
| 700 | 0.262600 | 0.801073 | 0.872079 |
| 800 | 0.262600 | 0.819277 | 0.870849 |
| 900 | 0.262600 | 0.897634 | 0.862239 |
| 1000 | 0.012400 | 0.893984 | 0.868389 |
| 1100 | 0.012400 | 0.911804 | 0.863469 |

Training finished at step 1,190 after 10 epochs, with mean training loss `0.11593230314114515` and reported runtime `2443.0516` seconds. The supplied log has no validation row at the final step; none has been added here.

Visible settings preserved in the cleaned notebook: learning rate `3e-5`, cosine scheduling, warmup ratio `0.1`, weight decay `0.01`, train/eval batch size `32`, validation and checkpoint saving every `100` steps, and best-checkpoint selection by accuracy.

The original preparation sampled the positive class to match 2,710 negative examples, then split 5,420 rows into 3,794 training / 813 validation / 813 test rows with stratification and seed 42. Its `resample(...)` call omitted `replace=False`; [scikit-learn defaults to sampling with replacement](https://scikit-learn.org/stable/modules/generated/sklearn.utils.resample.html). Because sampling happened before splitting, repeated examples could occur in both training and evaluation. The raw data and split membership were not supplied, so actual overlap has not been measured. The cleaned notebook addresses this for future runs; it does not retroactively change the reported historical result.

The training API targets [Transformers 4.53.3](https://huggingface.co/docs/transformers/v4.53.3/en/main_classes/trainer), the version recorded in the local model configuration. The complete historical package environment was not supplied; the requirements file is a setup for the cleaned workflow, not an exact historical environment lock.
