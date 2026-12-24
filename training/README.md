# FinBERT sentiment model

The latest FinBERT training run achieved **85% validation accuracy** (rounded from **84.55%**). The application's binary classifier uses labels `0 = NEGATIVE` and `1 = POSITIVE`. [results.json](results.json) records settings, evaluation metrics, dataset hashes, and the weights checksum for the installed model export, which comes from a separate run.

[finetune_finbert.ipynb](finetune_finbert.ipynb) runs the training setup on a Colab GPU. [train_finbert.py](train_finbert.py) provides the same workflow from the command line. Weights and datasets are stored separately from Git.

## Model configuration

| Setting | Value |
| --- | --- |
| Starting model | `ProsusAI/finbert` |
| Base revision | `0bc2ac10dda6929bcb1f77ccc43c7ec5c424f031` |
| Training examples | 6,016: 2,076 negative and 3,940 positive |
| Learning rate | `2e-5` |
| Optimizer | AdamW, weight decay `0.01` |
| Schedule | Cosine, warmup ratio `0.1` |
| Batch size | 8, with 4 gradient-accumulation steps; effective batch size 32 |
| Maximum input length | 256 tokens, with dynamic padding |
| Training limit | 10 epochs |
| Early stopping | 3 validation checks without improved accuracy |
| Validation and checkpoint saving | After each epoch |
| Seed | 42 |
| Exported checkpoint | Epoch 7, step 1,316 |

The three-class classifier head is replaced with a newly initialized two-class head. Training uses every training example. Cross-entropy loss is weighted by `N / (2 × class_count)`: approximately `1.44894` for negative examples and `0.76345` for positive examples. This gives both classes equal total weight across the training set. Validation loss is unweighted.

The exported model is the checkpoint with the highest validation accuracy. Test evaluation uses a separate command after checkpoint selection. The recorded run used a Tesla T4; its package versions and precision settings are included in [results.json](results.json).

## Datasets

| Dataset | Source file | Local file |
| --- | --- | --- |
| [Stock-Market Sentiment Dataset](https://www.kaggle.com/datasets/yash612/stockmarket-sentiment-dataset) | `stock_data.csv` | `training/data/stock_sentiment.csv` |
| [Sentiment Analysis for Financial News](https://www.kaggle.com/datasets/ankurzing/sentiment-analysis-for-financial-news), distributing Financial PhraseBank | `all-data.csv` | `training/data/all-data.csv` |

The stock CSV has `Text` and `Sentiment` columns. Labels `-1` and `0` map to negative; `1` maps to positive. The news CSV has no header, uses Latin-1 encoding, and contains sentiment followed by text. Neutral news examples are excluded.

Preprocessing removes missing or blank text and deduplicates examples using case folding and collapsed whitespace. Conflicting labels for the same normalized text raise an error. Stock posts are split into training, validation, and test sets using stratified 70/15/15 sampling with seed 42. Financial PhraseBank is used only for training because the [base FinBERT model was already fine-tuned on it](https://huggingface.co/ProsusAI/finbert). No normalized text overlaps across the splits.

| Split | Examples | Negative | Positive |
| --- | ---: | ---: | ---: |
| Training | 6,016 | 2,076 | 3,940 |
| Validation | 868 | 315 | 553 |
| Test | 868 | 316 | 552 |

Financial PhraseBank attribution: Malo, P., Sinha, A., Korhonen, P., Wallenius, J., and Takala, P. (2014), *Good debt or bad debt: Detecting semantic orientations in economic texts*, Journal of the Association for Information Science and Technology, 65(4), 782–796. Dataset terms and attribution are available on the linked source pages.

## Train on Colab

Open `finetune_finbert.ipynb` in Colab with **File → Upload notebook** and select **Runtime → Change runtime type → GPU**. Run the cells in order. The notebook uploads a code/data ZIP, installs dependencies, mounts Google Drive, streams training output, evaluates the exported model, and downloads a model bundle.

Create the input ZIP from the repository root after placing the CSVs in `training/data/`:

```sh
python3 - <<'PY'
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

output = Path('training/outputs/finbert-training-inputs.zip')
output.parent.mkdir(parents=True, exist_ok=True)
with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
    archive.write('training/train_finbert.py', 'train_finbert.py')
    archive.write('training/requirements.txt', 'requirements.txt')
    for name in ['stock_sentiment.csv', 'all-data.csv']:
        archive.write(Path('training/data') / name, 'data/' + name)
print(output.resolve())
PY
```

The notebook stores checkpoints and the exported model in `MyDrive/TradingApp/finbert`. To resume an interrupted session, restore the code/data files and dependencies, remount Drive, and rerun the training cell with the same output path. Completed training is skipped; unfinished training resumes from its latest complete checkpoint. Choose a new output folder when changing code, data, or settings.

## Command line

With Python 3.11 or newer and a CUDA GPU:

```sh
python -m pip install -r training/requirements.txt
python training/train_finbert.py train --data-dir training/data --output training/outputs/finbert
python training/train_finbert.py evaluate --output training/outputs/finbert
```

Add `--prepare-only` to the training command to check the data without loading a model. CPU execution requires an explicit `--device cpu`. W&B reporting is disabled.

Outputs include `model/`, `validation_results.json`, `test_results.json`, `configuration.json`, `environment.json`, and training checkpoints. The application loads the weights and tokenizer from `models/finetuned-finbert-2/`; copy the six exported model/tokenizer files there to install a trained model. Its aggregate `Neutral` result indicates a tie between positive and negative predictions.

To run the training tests without downloading a model:

```sh
python -m unittest discover -s training -p 'test_*.py' -v
```
