#!/usr/bin/env python3

# Copyright (C) Pipin Fitriadi - All Rights Reserved

# Unauthorized copying of this file, via any medium is strictly prohibited
# Proprietary and confidential
# Written by Pipin Fitriadi <pipinfitriadi@gmail.com>, 21 January 2026

import logging
from collections.abc import Callable
from io import BytesIO
from smtplib import SMTP
from typing import ClassVar
from unittest.mock import MagicMock

import pandas as pd
import pytest
from anyio import Path
from duckdb import DuckDBPyConnection
from google.cloud.bigquery import Client as BigqueryClient
from google.cloud.bigquery import Encoding, TimePartitioning, TimePartitioningType
from google.cloud.bigquery import SourceFormat as BigquerySourceFormat
from obs import ObsClient
from pandas.testing import assert_frame_equal
from pydantic import (
    AnyUrl,
    BaseModel,
    DirectoryPath,
    FilePath,
    HttpUrl,
    NameEmail,
    SecretStr,
    validate_call,
)
from pydantic.dataclasses import dataclass
from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, MetaData, Session, select, text

from voxrow.core.adapters.data.cryptography import AesGcmEncryptionDataAdapter
from voxrow.core.adapters.utils.database.bigquery import (
    get_client as bigquery_get_client,
)
from voxrow.core.adapters.utils.database.duckdb import AbstractDuckDB
from voxrow.core.adapters.utils.database.sqlmodel import PydanticJSON, SQLModelEntity
from voxrow.core.adapters.utils.storage.gcs import (
    get_client as gcs_get_client,
)
from voxrow.core.adapters.utils.storage.obs import (
    get_client as obs_get_client,
)
from voxrow.core.domain import domain_services, value_objects
from voxrow.core.services import handlers
from voxrow.core.services.unit_of_work.data import (
    bigquery,
    boto3,
    cryptography,
    duckdb,
    gcs,
    httpx,
    obs,
    pathlib,
    sqlmodel,
)
from voxrow.core.services.unit_of_work.message import smtplib


# Mocks
@pytest.fixture
def fake_bigquery_records() -> tuple[dict, ...]:
    return (dict(a=1, b="b"),)


@pytest.fixture
def mock_bigquery(
    fake_bigquery_records: tuple[dict, ...],
    monkeypatch: pytest.MonkeyPatch,
    mock_google_service_account: Callable,  # noqa: ARG001
) -> None:
    monkeypatch.setattr(
        "voxrow.core.adapters.utils.database.bigquery.Client",
        MagicMock(
            return_value=MagicMock(
                spec=BigqueryClient,
                load_table_from_uri=MagicMock(return_value=MagicMock(output_rows=1)),
                load_table_from_json=MagicMock(return_value=MagicMock(output_rows=1)),
                query=MagicMock(
                    return_value=MagicMock(
                        result=MagicMock(
                            return_value=fake_bigquery_records,
                        ),
                    ),
                ),
            )
        ),
    )


@pytest.fixture
def mock_httpx(dir_test_files: DirectoryPath, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "voxrow.core.adapters.data.httpx.get",
        MagicMock(
            return_value=MagicMock(
                json=MagicMock(
                    return_value=domain_services.loads_from_json(
                        (
                            dir_test_files / "jsonplaceholder" / "users" / "get.json"
                        ).read_text()
                    ),
                ),
            )
        ),
    )


@pytest.fixture
def mock_obs(
    fake_message_bytes: bytes,
    fake_parquet_bytes: BytesIO,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "voxrow.core.adapters.utils.storage.obs.ObsClient",
        MagicMock(
            return_value=MagicMock(
                spec=ObsClient,
                completeMultipartUpload=MagicMock(
                    **{"return_value.status": 200},
                ),
                getObject=MagicMock(
                    return_value=MagicMock(
                        status=200,
                        **{
                            "body.response.__enter__.return_value.read.side_effect": (
                                fake_message_bytes,
                                None,
                                fake_parquet_bytes.read(),
                                None,
                            ),
                        },
                    ),
                ),
                initiateMultipartUpload=MagicMock(
                    **{"return_value.status": 200},
                ),
            )
        ),
    )


@pytest.fixture
def mock_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "voxrow.core.services.unit_of_work.message.smtplib.SMTP",
        MagicMock(
            return_value=MagicMock(
                spec=SMTP,
                send_message=MagicMock(return_value={}),
            )
        ),
    )


@pytest.fixture
def fake_email() -> NameEmail:
    return "Pipin Fitriadi <pipinfitriadi@gmail.com>"


class FakeSQLModel(SQLModelEntity):
    metadata: ClassVar[MetaData] = MetaData()


class FakeJsonColumn(BaseModel):
    c: str


class FakeTable(FakeSQLModel, table=True):
    a: int
    b: FakeJsonColumn = Field(
        sa_type=PydanticJSON(FakeJsonColumn).with_variant(
            JSONB,
            value_objects.DbDialect.postgresql,
        )
    )
    __tablename__: str = "fake_table"


@dataclass(config=value_objects.CONFIG_DICT, frozen=True)
class FakeTransformDuckDB(AbstractDuckDB):
    @validate_call(config=value_objects.CONFIG_DICT, validate_return=True)
    def __call__(self, data: value_objects.Data) -> value_objects.Data:
        self.register(data)

        yield from self.get_data(
            self.connection.query(f"SELECT a * 2 AS b FROM {self.view_name};")  # noqa: S608
        )


class TestHandlersEtl:
    @pytest.mark.asyncio
    async def test_aes_gcm_encryption(
        self,
        fake_message_bytes: bytes,
        tmp_path: DirectoryPath,
    ) -> None:
        uow: cryptography.AesGcmEncryptionDataUnitOfWork = (
            cryptography.AesGcmEncryptionDataUnitOfWork(
                AesGcmEncryptionDataAdapter.generate_key()
            )
        )
        destination_file: FilePath = tmp_path / "destination.enc"
        source_file: FilePath = tmp_path / "source.txt"

        source_file.write_bytes(fake_message_bytes)

        await handlers.etl(
            source=source_file.open("rb"),
            destination=uow(
                destination=value_objects.EncryptionDestination(
                    destination_file.open("wb")
                ),
            ),
        )

        with (
            uow(
                source=value_objects.EncryptionSource(destination_file.open("rb")),
            ),
            uow.data.extract(source=uow.source) as data,
        ):
            assert data.read() == fake_message_bytes

    @pytest.mark.filterwarnings(
        "ignore::PendingDeprecationWarning:google.cloud.bigquery.table"
    )
    @pytest.mark.asyncio
    async def test_bigquery(  # noqa: PLR0913,PLR0917
        self,
        caplog: pytest.LogCaptureFixture,
        fake_bucket: str,
        fake_blob: str,
        fake_bigquery_records: tuple[dict, ...],
        fake_google_project_id: str,
        fake_google_service_account_file: FilePath,
        mock_bigquery: Callable,  # noqa: ARG002
    ) -> None:
        uow: bigquery.BigqueryDataUnitOfWork = bigquery.BigqueryDataUnitOfWork(
            bigquery_get_client(
                fake_google_project_id,
                fake_google_service_account_file,
            )
        )
        fake_dataset: str = "dataset"
        fake_table: str = "table"
        fake_logs: tuple = (
            (
                logging.INFO,
                f"Loaded into Google BigQuery '{fake_google_project_id}.{fake_dataset}.{fake_table}': 1 row",  # noqa: E501
            ),
        )
        schema: list = [
            value_objects.BigqquerySchemaField("date", "DATE", "REQUIRED"),
            value_objects.BigqquerySchemaField("a", "INTEGER"),
            {
                "name": "b",
                "mode": "REQUIRED",
                "type": "STRING",
                "description": "",
                "fields": [],
            },
        ]

        with uow(
            source=value_objects.BigquerySource(
                "SELECT '2026-11-11' AS date, 1 AS a, 'b' AS b;"
            )
        ):
            result: tuple = tuple(uow.data.extract(source=uow.source))

            assert result == fake_bigquery_records

        await handlers.etl(
            source=result,
            destination=uow(
                destination=value_objects.BigqueryDestination(
                    fake_google_project_id,
                    fake_dataset,
                    fake_table,
                    schema=schema,
                ),
            ),
        )

        assert (
            tuple((record.levelno, record.message) for record in caplog.records)
            == fake_logs
        )

        caplog.clear()

        await handlers.etl(
            source=[
                AnyUrl(f"{value_objects.Boto3Scheme.gs}://{fake_bucket}/{fake_blob}"),
            ],
            destination=uow(
                destination=value_objects.BigqueryDestination(
                    fake_google_project_id,
                    fake_dataset,
                    fake_table,
                    schema=schema,
                    write_disposition="WRITE_TRUNCATE",
                    source_format=BigquerySourceFormat.CSV,
                    skip_leading_rows=1,
                    field_delimiter=value_objects.CSV_DELIMITERS["COMMA"],
                    max_bad_records=0,
                    allow_quoted_newlines=True,
                    allow_jagged_rows=True,
                    encoding=Encoding.UTF_8,
                    time_partitioning=TimePartitioning(
                        type_=TimePartitioningType.DAY,
                        field="date",
                        require_partition_filter=True,
                    ),
                ),
            ),
        )

        assert (
            tuple((record.levelno, record.message) for record in caplog.records)
            == fake_logs
        )

    @pytest.mark.asyncio
    async def test_boto3(
        self,
        fake_bucket: str,
        fake_boto3_credential: value_objects.Boto3Credential,
        mock_boto3: Callable,  # noqa: ARG002
    ) -> None:
        key: str = "fake_file_new.json"
        uow: boto3.Boto3DataUnitOfWork = boto3.Boto3DataUnitOfWork(
            fake_boto3_credential,
            value_objects.Boto3Scheme.r2,
        )

        assert await handlers.etl(
            source=uow(
                source=value_objects.Boto3Source(fake_bucket, "fake_file_old.json"),
            ),
            destination=uow(
                destination=value_objects.Boto3Destination(
                    fake_bucket,
                    key,
                    value_objects.ContentType.json,
                ),
            ),
        ) == AnyUrl(f"{value_objects.Boto3Scheme.r2}://{fake_bucket}/{key}")

    @pytest.mark.asyncio
    async def test_duckdb(self, fake_duckdb_conn: DuckDBPyConnection) -> None:
        data: tuple[dict, ...] = (dict(b=2),)
        destination_table: str = "destination"
        uow: duckdb.DuckDBDataUnitOfWork = duckdb.DuckDBDataUnitOfWork(
            value_objects.DuckDBConfig(fake_duckdb_conn, as_iterator=True)
        )
        table: value_objects.Table = await handlers.etl(
            source=fake_duckdb_conn.query("SELECT 1 AS a;"),
            destination=uow(
                destination=value_objects.DuckDBDestination(
                    f"""
                    CREATE TABLE
                        {destination_table}
                    AS
                    SELECT
                        *
                    FROM
                        source
                    ;
                    """,  # noqa: S608
                    table=value_objects.Table(
                        destination_table,
                        "main",
                    ),
                ),
            ),
            transform=FakeTransformDuckDB(
                fake_duckdb_conn,
                "fake_table",
                fetch_size=5,
                as_iterator=True,
            ),
        )

        with uow(
            source=value_objects.DuckDBSource(
                f"SELECT * FROM {table.schema}.{table.name};",  # noqa: S608
            ),
        ):
            assert tuple(uow.data.extract(source=uow.source)) == data

    @pytest.mark.asyncio
    async def test_gcs(  # noqa: PLR0913,PLR0917
        self,
        fake_bucket: str,
        fake_blob: str,
        fake_data: value_objects.Data,
        fake_google_project_id: str,
        fake_google_service_account_file: FilePath,
        dir_test_files: DirectoryPath,
        mock_gcs: Callable,  # noqa: ARG002
    ) -> None:
        uow: gcs.GcsDataUnitOfWork = gcs.GcsDataUnitOfWork(
            gcs_get_client(
                fake_google_project_id,
                fake_google_service_account_file,
            )
        )

        assert await handlers.etl(
            source=fake_data,
            destination=uow(
                destination=value_objects.GcsDestination(
                    fake_blob,
                    fake_bucket,
                    content_type=value_objects.ContentType.csv,
                ),
            ),
            transform=domain_services.DumpsToCsv(),
        ) == AnyUrl(f"{value_objects.Boto3Scheme.gs}://{fake_bucket}/{fake_blob}")

        with uow(source=value_objects.GcsSource(fake_blob, fake_bucket)):
            assert (
                uow.data.extract(source=uow.source).read()
                == (dir_test_files / "with-header.csv").read_text()
            )

    def test_httpx(self, mock_httpx: Callable) -> None:  # noqa: ARG002
        fake_user_total: int = 10

        with httpx.HttpxDataUnitOfWork()(
            source=value_objects.HttpxSource(
                "https://jsonplaceholder.typicode.com/users"
            ),
        ) as uow:
            assert len(uow.data.extract(source=uow.source)) == fake_user_total

    @pytest.mark.filterwarnings(
        "ignore:ssl.PROTOCOL_TLS is deprecated:DeprecationWarning"
    )
    @pytest.mark.filterwarnings(
        "ignore:datetime.datetime.utcnow\\(\\):DeprecationWarning:obs.client"
    )
    @pytest.mark.asyncio
    async def test_obs(  # noqa: PLR0913,PLR0917
        self,
        fake_bucket: str,
        fake_message: str,
        fake_message_bytes: bytes,
        fake_pandas_dataframe: pd.DataFrame,
        tmp_path: DirectoryPath,
        mock_obs: Callable,  # noqa: ARG002
    ) -> None:
        uow: obs.ObsDataUnitOfWork = obs.ObsDataUnitOfWork(
            obs_get_client(
                SecretStr("AccessKeyID"),
                SecretStr("SecretAccessKey"),
                HttpUrl("https://obs.ap-southeast-1.myhuaweicloud.com"),
            )
        )

        with (
            uow(
                source=value_objects.ObsSource(
                    fake_bucket,
                    "file.txt",
                    value_objects.ContentType.text,
                ),
            ),
            BytesIO() as value,
            uow.data.extract(source=uow.source) as data,
        ):
            while True:
                chunk: any | None = data.read()

                if not chunk:
                    break

                value.write(chunk)

            value.seek(0)

            assert value.read().decode(value_objects.ENCODING) == fake_message

        with (
            uow(
                source=value_objects.ObsSource(
                    fake_bucket,
                    "file.parquet",
                    value_objects.ContentType.parquet,
                ),
            ),
            BytesIO() as value,
            uow.data.extract(source=uow.source) as data,
        ):
            while True:
                chunk: any | None = data.read()

                if not chunk:
                    break

                value.write(chunk)

            value.seek(0)
            assert_frame_equal(
                fake_pandas_dataframe,
                pd.read_parquet(value),
            )

        object_key: str = "file.mp4"
        fake_file: FilePath = tmp_path / object_key

        fake_file.write_bytes(fake_message_bytes)

        assert await handlers.etl(
            source=fake_file.open(mode="rb"),
            destination=uow(
                destination=value_objects.ObsDestination(
                    fake_bucket,
                    object_key,
                    value_objects.ContentType.mp4,
                ),
            ),
        ) == AnyUrl(f"{value_objects.Boto3Scheme.obs}://{fake_bucket}/{object_key}")

    @pytest.mark.asyncio
    async def test_pathlib(
        self,
        fake_message: str,
        fake_message_bytes: bytes,
        tmp_path: DirectoryPath,
    ) -> None:
        uow: pathlib.PathDataUnitOfWork = pathlib.PathDataUnitOfWork()

        with (tmp_path / "file.txt").open(mode="w+") as temp_file:
            file: Path = await handlers.etl(
                source=fake_message,
                destination=uow(
                    destination=value_objects.PathDestination(temp_file.name)
                ),
            )

        assert file == Path(temp_file.name)
        assert file.read_text() == fake_message

        with (tmp_path / "file.dat").open(mode="wb+") as temp_file:
            file: Path = await handlers.etl(
                source=fake_message_bytes,
                destination=uow(
                    destination=value_objects.PathDestination(
                        temp_file.name,
                        is_bytes=True,
                    ),
                ),
            )

            assert file == Path(temp_file.name)

            with uow(
                source=value_objects.PathSource(
                    file,
                    is_bytes=True,
                ),
            ):
                assert uow.data.extract(source=uow.source) == fake_message_bytes

        with (
            pytest.raises(
                ValueError,
                match="destination or source must not be empty",
            ),
            uow(),
        ):
            pass  # pragma: no cover

    @pytest.mark.asyncio
    async def test_sqlmodel(self, fake_db_engine: Engine) -> None:
        fake_json_column: FakeJsonColumn = FakeJsonColumn(c="tes")

        FakeSQLModel.metadata.create_all(fake_db_engine)

        with Session(fake_db_engine) as session:
            uow: sqlmodel.SQLModelDataUnitOfWork = sqlmodel.SQLModelDataUnitOfWork(
                session
            )

            await handlers.etl(
                source=uow(source=value_objects.SQLModelSource(text("SELECT 1 AS a;"))),
                destination=uow(
                    destination=value_objects.SQLModelDestination(FakeTable)
                ),
                transform=lambda data: ({**row, "b": fake_json_column} for row in data),
            )

            fake_row: FakeTable = session.exec(
                select(FakeTable).where(FakeTable.a == 1)
            ).first()

            fake_row.delete()

        assert fake_row.a == 1
        assert fake_row.b.c == fake_json_column.c
        assert fake_row.deleted_at is not None


class TestHandlersMessage:
    def test_smtp(self, fake_email: NameEmail, mock_smtp: Callable) -> None:  # noqa: ARG002
        assert (
            handlers.send_message(
                smtplib.SmtpMessageUnitOfWork("localhost", 25),
                message=value_objects.SmtpMessage(
                    "html",
                    """
                    <!DOCTYPE html>
                    <html lang="en"/>
                        <head>
                            <meta charset="UTF-8"/>
                            <meta
                                name="viewport"
                                content="width=device-width, initial-scale=1.0"
                            />
                            <title>Test</title>
                        </head>
                        <body>
                            Hello World!
                        </body>
                    </html>
                    """,
                    "Test",
                ),
                destination=value_objects.SmtpDestination(
                    fake_email,
                    (fake_email,),
                ),
            ).success
            is True
        )
