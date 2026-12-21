# FinBERT training

[finetune_finbert.ipynb](finetune_finbert.ipynb) fine-tunes `ProsusAI/finbert` for two labels: `0 = NEGATIVE`, `1 = POSITIVE`. The application's sentiment script expects those names. Neutral examples are excluded from training; the app's aggregate `Neutral` result is a tie between positive and negative predictions.

The notebook covers data preparation, training, evaluation, and model export. It uses dynamic padding and a configurable maximum length of 256 tokens.

To run the application without retraining, download the weights and tokenizer from the [FinBERT release](https://github.com/atshah29/TradingApp/releases/tag/finbert-v1.0.0).

## Run

From the repository root, with Python 3.11 or 3.12:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r training/requirements.txt
mkdir -p training/data
python -m notebook training/finetune_finbert.ipynb
```

## Datasets

The notebook trains on labeled stock-market posts and financial-news sentences from these datasets:

| Dataset | Source download | Notebook file |
| --- | --- | --- |
| [Stock-Market Sentiment Dataset](https://www.kaggle.com/datasets/yash612/stockmarket-sentiment-dataset) (`yash612`) | `stock_data.csv` | Rename to `training/data/stock_sentiment.csv` |
| [Sentiment Analysis for Financial News](https://www.kaggle.com/datasets/ankurzing/sentiment-analysis-for-financial-news), distributing Financial PhraseBank | `all-data.csv` | Place at `training/data/all-data.csv` |

Download and extract these datasets from their source pages, then place the CSVs at the paths above. Kaggle may require signing in to download. The raw data stays outside Git; source pages include the dataset terms and attribution.

The stock dataset contains 5,791 examples: 3,685 positive and 2,106 negative. The news CSV contains 4,846 examples: 1,363 positive, 604 negative, and 2,879 neutral. Excluding neutral news leaves 7,758 examples before deduplication, including 2,710 negatives.

Input formats:

| File | Format |
| --- | --- |
| `training/data/stock_sentiment.csv` | Header row with `Text` and `Sentiment`; source labels `-1` (negative) and `1` (positive); normalized `0` negatives are also accepted |
| `training/data/all-data.csv` | No header, Latin-1 encoding, two columns in order: sentiment (`negative`, `neutral`, `positive`), text |

The notebook maps stock labels `-1` and `0` to `NEGATIVE`, and `1` to `POSITIVE`. Unknown labels raise an error. Neutral news examples are excluded from binary training.

Financial PhraseBank attribution: Malo, P., Sinha, A., Korhonen, P., Wallenius, J., and Takala, P. (2014), *Good debt or bad debt: Detecting semantic orientations in economic texts*, Journal of the Association for Information Science and Technology, 65(4), 782–796.

## Training and export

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

Data preparation drops missing/blank text, validates labels, and combines the two input files. It removes duplicate texts using case folding and collapsed whitespace for comparison; conflicting labels for the same normalized text stop the run so they can be reviewed. Original text is retained for tokenization.

It then creates stratified 70%/15%/15% train/validation/test splits with seed 42. Only the training split is balanced, sampling each class down to the smaller class size **without replacement**. Validation and test retain their class distributions. Assertions check that normalized texts do not overlap across splits.

To check data preparation without downloading or training a model:

```sh
python -m unittest discover -s training -p 'test_*.py' -v
```

## July 2025 training results

Run: `finetune-sentiment-balanced` (`je4sth3k`), July 26, 2025.

The best logged validation accuracy is **0.872079 (87.21%) at step 700**, on 813 validation examples. Held-out test accuracy was not recorded in this log.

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

Training finished at step 1,190 after 10 epochs, with mean training loss `0.11593230314114515` and reported runtime `2443.0516` seconds. The last logged validation row is step 1,100.

Training settings: learning rate `3e-5`, cosine scheduling, warmup ratio `0.1`, weight decay `0.01`, train/eval batch size `32`, validation and checkpoint saving every `100` steps, and best-checkpoint selection by accuracy.

This run balanced the classes to 2,710 examples each before splitting into 3,794 training / 813 validation / 813 test rows. Sampling used replacement, so repeated examples could cross split boundaries. The current notebook deduplicates and splits first, then balances only the training set without replacement. Its evaluation metrics are saved with each new run.

The notebook uses [Transformers 4.53.3](https://huggingface.co/docs/transformers/v4.53.3/en/main_classes/trainer). Dependencies are listed in [requirements.txt](requirements.txt).
