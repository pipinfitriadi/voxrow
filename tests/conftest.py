#!/usr/bin/env python3

# Copyright (C) Pipin Fitriadi - All Rights Reserved

# Unauthorized copying of this file, via any medium is strictly prohibited
# Proprietary and confidential
# Written by Pipin Fitriadi <pipinfitriadi@gmail.com>, 2 March 2026

from collections.abc import Callable
from io import BytesIO
from unittest.mock import MagicMock

import pandas as pd
import pytest
from botocore.client import BaseClient
from duckdb import DuckDBPyConnection, connect
from google.api_core.page_iterator import HTTPIterator
from google.cloud.storage import Blob
from google.cloud.storage import Client as GcsClient
from google.oauth2.service_account import Credentials
from pydantic import AnyUrl, DirectoryPath, FilePath
from sqlalchemy import Engine

from voxrow.core.adapters.utils.database import sqlmodel
from voxrow.core.domain import domain_services, value_objects


# Fixtures
@pytest.fixture
def dir_test_files() -> DirectoryPath:
    return DirectoryPath("tests") / "files"


@pytest.fixture
def fake_blob() -> str:
    return "directory/with-header.csv"


@pytest.fixture
def fake_boto3_credential() -> value_objects.Boto3Credential:
    return value_objects.Boto3Credential(
        "https://123.r2.cloudflarestorage.com",
        "123",
        "123",
    )


@pytest.fixture
def fake_bucket() -> str:
    return "examplebucket"


@pytest.fixture
def fake_data() -> value_objects.Data:
    return (
        dict(date="2026-11-11", a="1", b="abc"),
        dict(date="2026-12-12", a="2", b="def"),
    )


@pytest.fixture
def fake_db_dsn(tmp_path: DirectoryPath) -> value_objects.DatabaseType:
    return AnyUrl(f"sqlite:///{tmp_path}/database.sqlite3")


@pytest.fixture
def fake_db_engine(fake_db_dsn: value_objects.DatabaseType) -> Engine:
    return sqlmodel.get_db_engine(fake_db_dsn)


@pytest.fixture
def fake_duckdb_conn() -> DuckDBPyConnection:
    return connect()


@pytest.fixture
def fake_google_project_id() -> str:
    return "project-id"


@pytest.fixture
def fake_google_service_account_file(dir_test_files: DirectoryPath) -> FilePath:
    return dir_test_files / "google" / "service_account.json"


@pytest.fixture
def fake_message() -> str:
    return "Test"


@pytest.fixture
def fake_message_bytes(fake_message: str) -> bytes:
    return fake_message.encode()


@pytest.fixture
def fake_pandas_dataframe(fake_data: value_objects.Data) -> pd.DataFrame:
    return pd.DataFrame(fake_data)


@pytest.fixture
def fake_parquet_bytes(fake_data: value_objects.Data) -> BytesIO:
    with domain_services.dumps_to_parquet(fake_data) as buffer:
        yield buffer


# Mocks
@pytest.fixture
def mock_boto3(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "voxrow.core.adapters.utils.storage.boto3.boto3.client",
        MagicMock(
            return_value=MagicMock(
                spec=BaseClient,
                copy_object=MagicMock(),
                delete_object=MagicMock(),
                get_paginator=MagicMock(
                    return_value=MagicMock(
                        paginate=MagicMock(
                            return_value=(
                                dict(
                                    Contents=(dict(Key="fake_file.json"),),
                                ),
                            ),
                        )
                    )
                ),
                get_object=MagicMock(),
                put_object=MagicMock(),
            )
        ),
    )


@pytest.fixture
def mock_google_service_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "voxrow.core.adapters.utils.database.bigquery.Credentials.from_service_account_file",
        MagicMock(return_value=MagicMock(spec=Credentials)),
    )


@pytest.fixture
def mock_gcs(
    fake_bucket: str,
    fake_blob: str,
    dir_test_files: DirectoryPath,
    monkeypatch: pytest.MonkeyPatch,
    mock_google_service_account: Callable,  # noqa: ARG001
) -> None:
    mock_blob: MagicMock = MagicMock(
        spec=Blob,
        content_type=value_objects.ContentType.csv,
        open=(dir_test_files / "with-header.csv").open,
    )

    mock_blob.configure_mock(name=fake_blob, bucket=fake_bucket)
    monkeypatch.setattr(
        "voxrow.core.adapters.utils.storage.gcs.Client",
        MagicMock(
            return_value=MagicMock(
                spec=GcsClient,
                list_blobs=MagicMock(
                    spec=HTTPIterator,
                    return_value=(mock_blob for _ in range(1)),
                ),
                bucket=MagicMock(
                    return_value=MagicMock(get_blob=MagicMock(return_value=mock_blob))
                ),
            )
        ),
    )
