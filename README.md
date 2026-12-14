# A Learning-Based System for Continuous Hotel Room Rate Monitoring and Short-Term Forecasting in Vietnam

Master of Software Engineering capstone project, FPT University, 2026.
Author: Dang Nguyen Minh An.

The system records the Booking.com room rates of hotels in Ho Chi Minh City, Hanoi, Vung Tau, Da Lat and Phu Quoc, turns the repeated readings into a forecasting dataset, compares forecasting models and shows the results in web apps for hoteliers and travellers.

## What the project achieved

- A collection system with an operator web app, a durable job queue and a browser worker. From 18 August to 30 November 2026 it stored 7,030,155 price observations, including 103,129 sold-out records.
- A data pipeline that checks quality, keeps one comparable room offer for each hotel and check-in date, and splits the data by time with gaps between periods.
- A dataset of 403,899 daily samples in 23,991 price series from 339 hotels. Checks of labels, periods, gaps and lagged inputs found no violation.
- An evaluation of regression, weighted loss, direction classification and neural network models against persistence, which keeps the current price.
- Hotelier and customer web apps with price history, competitor comparison and an experimental forecast view.

### Test results

Lift is the reduction in mean absolute error compared with persistence, with a 95% bootstrap interval over hotels. The test period runs from 10 to 30 November 2026.

| Days ahead | Selected model | Lift on test | Persistence within 20% of the later price |
|---|---|---|---|
| 1 | XGBoost, absolute error | -1.06% [-3.24, +0.87] | 98.00% |
| 3 | XGBoost, absolute error | +0.45% [-1.62, +2.06] | 95.61% |
| 14 | Histogram gradient boosting, fixed settings | +2.50% [+0.92, +4.10], seven observation dates only | 90.84% |

No learned model qualified for default forecasts, because none gave a reliable improvement over keeping the current price at one and three days. Most prices did not change over these horizons, so the applications repeat the current price by default and show model forecasts only in the experimental view. Seven days ahead was examined as an exploratory case.

## Contents

| Path | Content |
|---|---|
| `hotel-price-intelligence/backend` | FastAPI service, crawler and durable job queue, warehouse build, dashboard API |
| `hotel-price-intelligence/scraper-frontend` | Operator web app: upload the hotel list and follow crawl runs |
| `hotel-price-intelligence/dashboard-frontend` | Hotelier and customer web apps |
| `hotel-price-intelligence/eda` | Exploratory analysis code and notebooks |
| `hotel-price-intelligence/ml` | Dataset builder, training and evaluation code |
| `hotel-price-intelligence/data/serving` | Demo data for the dashboard apps |
| `hotel-price-intelligence/data/sample_hotel_list.xlsx` | Five hotels, one per city, for trying the crawler |
| `hotel-price-intelligence/data/vn_holidays.csv` | Vietnamese holiday and event calendar |
| `documents` | Proposal, progress report and thesis |

The model dataset `ds_20261201_off2` is not stored in this repository. It is submitted separately and belongs in `dataset/ds_20261201_off2`.

## Requirements

- Windows with PowerShell (the commands below)
- Python 3.13
- Node.js 24
- MySQL 8 and Google Chrome, for the crawler only
- Internet access to install the libraries

If PowerShell reports that running scripts is disabled, type `npm.cmd` where the commands say `npm`.

## 1. Dashboard demo

The dashboard needs no database. Start its API:

```powershell
cd hotel-price-intelligence/backend
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe dashboard_main.py
```

In a second terminal, start a web app:

```powershell
cd hotel-price-intelligence/dashboard-frontend
npm ci
npm run dev:hotelier
```

The hotelier app opens at `http://localhost:3100`. The customer app starts with `npm run dev:customer` and opens at `http://localhost:3101`.

The demo shows prices observed up to 30/11/2026. It is not a live price feed. The main view carries the last observed listed price forward and uses no trained model. The experimental preview view shows forecasts of the models from a separate snapshot.

## 2. Crawler

Create the database and its tables, then create `hotel-price-intelligence/backend/.env`:

```powershell
cd hotel-price-intelligence/backend
mysql -u root -p -e "source app/database/setup.sql"
Set-Content -Encoding ascii .env 'DB_PASSWORD=<your MySQL password>'
```

`DB_HOST`, `DB_PORT`, `DB_NAME` and `DB_USER` default to `localhost`, `3306`, `hotel_price_intel` and `root`. If `mysql` is not found, use the full path of `mysql.exe` in the `bin` folder of MySQL.

After the installation in section 1, load the register of unusual prices, once per new database. The Excel export of a run is refused without it:

```powershell
cd hotel-price-intelligence/backend
.\venv\Scripts\python.exe scripts/provision_anomaly_source_identity.py --source-code local
.\venv\Scripts\python.exe scripts/sync_anomaly_registry.py --source-code local --apply
```

Then start the API and the worker in two terminals:

```powershell
cd hotel-price-intelligence/backend
.\venv\Scripts\python.exe -m uvicorn main:app --port 8000
```

```powershell
cd hotel-price-intelligence/backend
.\venv\Scripts\python.exe scripts/run_worker.py
```

Start the operator web app:

```powershell
cd hotel-price-intelligence/scraper-frontend
npm ci
npm run dev
```

Open `http://localhost:3000`, upload `data/sample_hotel_list.xlsx`, choose one or more check-in dates and start the run. The worker opens Chrome and reads public Booking.com pages, so the result depends on the live site.

After the installations above, this command starts the API, the worker and the operator web app together:

```powershell
powershell -ExecutionPolicy Bypass -File hotel-price-intelligence/start_project.ps1
```

It prints three process IDs. Stop each of them with `taskkill /PID <id> /T /F`.

## 3. Training

Official training ran on Google Colab. Build the regression notebook with:

```powershell
cd hotel-price-intelligence/ml/regression/v4
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r ../requirements-train-v3.txt
.\venv\Scripts\python.exe scripts/build_colab_notebook.py --out <folder> --delivery-id <name>
```

The notebook reads the dataset from Google Drive, not from this repository. Copy the dataset folder `dataset/ds_20261201_off2` to `MyDrive/CAPSTONE/Datasets/ds_20261201_off2/` before running it; the generated instructions call the local source `outputs/datasets/ds_20261201_off2`, which is this folder. If that Drive folder already holds another copy under the same name, use a different folder and change `DATASET_SRC` in the notebook. The notebook checks every dataset file against its recorded checksum.

`samples.parquet` is identical to the file used for the reported results. Three report files in the dataset had local file paths removed, so the dataset manifest in the submitted copy differs from the one of the official run. The code identifiers differ too, because comments were removed.

Library versions for the other model families are listed in `ml/classification/v2/requirements.txt`, `ml/deep_learning/v2/requirements.txt` and `ml/shared/requirements.txt`. Install each into its own environment, because they pin different versions of pandas and scikit-learn. The deep learning list installs the CPU build of PyTorch; the official run used the CUDA 11.8 build (`2.7.1+cu118`).

## What cannot be run from this repository

- The two exploratory analysis notebooks need the data warehouse database and the exported analysis tables. `samples.parquet` serves model training only.
- The dataset builder needs the data warehouse database.
- The classification, deep learning and weighted loss notebook builders are bound to the original regression run, whose delivery and results are not included.
- The preview export, diagnostics and extended weighted loss runners depend on records of the original runs.
- The scripts that rebuild the demo data (`backend/scripts/build_serving_snapshot.py` and `build_preview_snapshot.py`) need trained model files or a hotel metadata export, which are not included.
- The test suite is not included.

