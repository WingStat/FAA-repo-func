"""Offline tests (pip install pytest 'moto[s3]'): the newest file must win after S3 listings span several pages."""
import os
import sys
import time
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lamda_scripts"))

os.environ.update(AWS_ACCESS_KEY_ID="test", AWS_SECRET_ACCESS_KEY="test",
                  AWS_DEFAULT_REGION="us-east-1")

from api_handler import FAADataAPI  # noqa: E402
from data_transformer import FAADataTransformer  # noqa: E402

BUCKET = "faa-test"


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client("s3")
        client.create_bucket(Bucket=BUCKET)
        yield client


@pytest.mark.parametrize("runs", [1, 100, 101, 1005])
def test_api_picks_newest_csv(s3, runs):
    # Timestamped names, written oldest first, like the transformer does.
    keys = [f"data/transformed/faa_registry_cleaned_{i:06d}.csv" for i in range(runs)]
    for key in keys[:-1]:
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"old")
    # S3 LastModified has one-second resolution, so make the last write clearly newer.
    time.sleep(1.1)
    s3.put_object(Bucket=BUCKET, Key=keys[-1], Body=b"new")

    api = FAADataAPI({"s3_bucket": BUCKET})
    assert api.get_latest_transformed_csv() == keys[-1]


@pytest.mark.parametrize("runs", [1, 250, 251])
def test_transformer_picks_newest_extract(s3, runs):
    # The downloader writes four objects per run.
    for i in range(runs):
        for name in ("MASTER.txt", "ACFTREF.txt", "ENGINE.txt", "metadata.json"):
            s3.put_object(Bucket=BUCKET, Key=f"data/extracted/faa_extract_{i:06d}/{name}", Body=b"x")

    transformer = FAADataTransformer({"s3_bucket": BUCKET})
    assert transformer._find_latest_extract_directory() == f"data/extracted/faa_extract_{runs - 1:06d}/"
