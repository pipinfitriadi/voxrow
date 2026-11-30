#!/usr/bin/env python3

# Copyright (C) Pipin Fitriadi - All Rights Reserved

# Unauthorized copying of this file, via any medium is strictly prohibited
# Proprietary and confidential
# Written by Pipin Fitriadi <pipinfitriadi@gmail.com>, 18 May 2026

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Callable

from google.cloud.bigquery import (
    Client,
    LoadJob,
    LoadJobConfig,
    QueryJob,
    Table,
)
from pydantic import AnyUrl, PositiveInt, TypeAdapter, validate_call
from pydantic.dataclasses import dataclass

from ...domain import value_objects
from ..utils.database import bigquery
from . import AbstractDataPort

if TYPE_CHECKING:
    from google.cloud.bigquery.table import RowIterator, _EmptyRowIterator

logger: logging.Logger = logging.getLogger(__name__)


@dataclass(config=value_objects.CONFIG_DICT, frozen=True)
class BigqueryDataAdapter(AbstractDataPort):
    client: Client

    @validate_call(config=value_objects.CONFIG_DICT, validate_return=True)
    def extract(self, *, source: value_objects.BigquerySource) -> value_objects.Data:
        query_job: QueryJob = self.client.query(source.query)  # API request
        rows: RowIterator | _EmptyRowIterator = query_job.result(
            page_size=source.page_size,
        )  # Waits for query to finish

        for row in rows:
            yield dict(row)

    @validate_call(config=value_objects.CONFIG_DICT, validate_return=True)
    async def load(
        self,
        data: value_objects.Data,
        *,
        destination: value_objects.BigqueryDestination,
    ) -> value_objects.ResourceLocation:
        table_ref: str = (
            f"{destination.project}.{destination.dataset}.{destination.table}"
        )
        type_adapter: TypeAdapter = TypeAdapter(value_objects.BigqueryDestination)
        table: Table = Table(table_ref)

        if (
            isinstance(data, AnyUrl) and data.scheme == value_objects.Boto3Scheme.gs
        ) or (
            isinstance(data, Sequence)
            and len(data) > 0
            and isinstance(data[0], AnyUrl)
            and data[0].scheme == value_objects.Boto3Scheme.gs
        ):
            func_load_table: Callable = self.client.load_table_from_uri
            data: str | tuple[str, ...] = (
                str(data)
                if isinstance(data, AnyUrl)
                else tuple(str(uri) for uri in data)
            )
        else:
            func_load_table: Callable = self.client.load_table_from_json

        job: LoadJob = func_load_table(
            data,
            table,
            job_config=LoadJobConfig(
                schema=(
                    tuple(
                        bigquery.schema_field_mapper(field)
                        for field in destination.schema
                    )
                    if destination.schema
                    else None
                ),
                write_disposition=destination.write_disposition,
                **{
                    key: value
                    for key, value in {
                        **destination.__dict__,
                        **type_adapter.dump_python(
                            destination,
                            warnings=False,
                        ),
                    }.items()
                    if key not in type_adapter.core_schema["schema"]["fields"]
                },
            ),
        )

        job.result()

        rows: PositiveInt = job.output_rows or 0

        logger.info(
            "Loaded into Google BigQuery '%s': %s row%s",
            table_ref,
            f"{rows:,}",
            "s" if rows > 1 else "",
        )

        return table_ref
