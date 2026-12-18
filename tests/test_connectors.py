"""Connectors on small hand-written files: each rule in docs/model.md section 4, one test each."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from mro_completeness.connectors import (
    AssetsConnector,
    PartsIssuesConnector,
    SensorReadingsConnector,
    WorkOrdersConnector,
    load_dataset,
)
from mro_completeness.model import (
    ANOMALY_COMPLETED_BEFORE_REPORTED,
    ANOMALY_DUPLICATE_ID,
    ANOMALY_MALFORMED_ROW,
    ANOMALY_MISSING_COLUMN,
    ANOMALY_ROW_SKIPPED,
    ANOMALY_SOURCE_MISSING,
    ANOMALY_UNEXPECTED_COLUMN,
    ANOMALY_UNPARSEABLE_VALUE,
)

WO_HEADER = ("work_order_id,asset_ref,work_type,reported_at,completed_at,symptom_text,failure_mode,"
             "technician,labor_hours")
GOOD_WO = "WO-1,P-01,corrective,2025-01-10T08:00,2025-01-10T12:00,Seal leaking,seal_leak,A. Tech,3.5"


def write(folder: Path, name: str, *lines: str) -> Path:
    (folder / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


def kinds(result) -> list[tuple[str, str | None]]:
    return [(a.kind, a.record_id) for a in result.anomalies]


def test_a_clean_work_order_row_becomes_a_record_with_typed_fields_and_no_anomalies(tmp_path):
    result = WorkOrdersConnector().load(write(tmp_path, "work_orders.csv", WO_HEADER, GOOD_WO))
    [work_order] = result.records
    assert work_order.reported_at == datetime(2025, 1, 10, 8, 0)
    assert work_order.labor_hours == 3.5
    assert work_order.work_type == "corrective"
    assert result.anomalies == []


def test_an_empty_cell_becomes_none_without_an_anomaly(tmp_path):
    row = "WO-1,P-01,corrective,2025-01-10T08:00,,Seal leaking,,,"
    result = WorkOrdersConnector().load(write(tmp_path, "work_orders.csv", WO_HEADER, row))
    [work_order] = result.records
    assert (work_order.completed_at, work_order.failure_mode, work_order.technician,
            work_order.labor_hours) == (None, None, None, None)
    assert result.anomalies == []


def test_a_cell_of_only_spaces_counts_as_empty(tmp_path):
    row = "WO-1,  ,corrective,2025-01-10T08:00,,Seal leaking,,,"
    result = WorkOrdersConnector().load(write(tmp_path, "work_orders.csv", WO_HEADER, row))
    assert result.records[0].asset_ref is None
    assert result.anomalies == []


@pytest.mark.parametrize(
    ("column", "bad_value"),
    [("reported_at", "10/01/2025 08:00"), ("labor_hours", "3h30"), ("labor_hours", "nan"),
     ("work_type", "Corrective"), ("work_type", "inspection")],
)
def test_a_value_that_does_not_parse_becomes_none_and_is_recorded_as_an_anomaly(
    tmp_path, column, bad_value
):
    cells = dict(zip(WO_HEADER.split(","), GOOD_WO.split(",")))
    cells[column] = bad_value
    result = WorkOrdersConnector().load(
        write(tmp_path, "work_orders.csv", WO_HEADER, ",".join(cells.values())))
    [work_order] = result.records
    assert getattr(work_order, column) is None
    [anomaly] = result.anomalies
    assert (anomaly.kind, anomaly.record_id) == (ANOMALY_UNPARSEABLE_VALUE, "WO-1")
    assert column in anomaly.detail and bad_value in anomaly.detail


def test_completed_before_reported_keeps_both_timestamps_and_is_recorded(tmp_path):
    row = "WO-1,P-01,corrective,2025-01-10T08:00,2025-01-09T12:00,Seal leaking,seal_leak,A. Tech,3"
    result = WorkOrdersConnector().load(write(tmp_path, "work_orders.csv", WO_HEADER, row))
    [work_order] = result.records
    assert work_order.reported_at == datetime(2025, 1, 10, 8, 0)
    assert work_order.completed_at == datetime(2025, 1, 9, 12, 0)
    assert kinds(result) == [(ANOMALY_COMPLETED_BEFORE_REPORTED, "WO-1")]


def test_completed_at_the_same_moment_as_reported_is_not_an_anomaly(tmp_path):
    row = "WO-1,P-01,corrective,2025-01-10T08:00,2025-01-10T08:00,Seal leaking,seal_leak,A. Tech,0"
    result = WorkOrdersConnector().load(write(tmp_path, "work_orders.csv", WO_HEADER, row))
    assert result.anomalies == []


def test_duplicate_work_order_ids_keep_every_row_and_record_each_extra_one(tmp_path):
    result = WorkOrdersConnector().load(
        write(tmp_path, "work_orders.csv", WO_HEADER, GOOD_WO, GOOD_WO, GOOD_WO))
    assert len(result.records) == 3
    assert kinds(result) == [(ANOMALY_DUPLICATE_ID, "WO-1")] * 2


def test_duplicate_asset_and_parts_issue_ids_are_recorded_too(tmp_path):
    write(tmp_path, "assets.csv", "asset_id,asset_name,asset_type,location,installed_on",
          "P-01,Pump 1,pump,Plant,2010-05-01", "P-01,Pump 1 again,pump,Plant,2010-05-01")
    write(tmp_path, "parts_issues.csv",
          "issue_id,work_order_id,part_number,part_description,quantity,issued_at",
          "PI-1,WO-1,X-1,Seal,1,2025-01-10T09:00", "PI-1,,X-1,Seal,1,2025-01-10T09:00")
    assert kinds(AssetsConnector().load(tmp_path)) == [(ANOMALY_DUPLICATE_ID, "P-01")]
    assert kinds(PartsIssuesConnector().load(tmp_path)) == [(ANOMALY_DUPLICATE_ID, "PI-1")]


def test_a_parts_issue_with_no_work_order_id_is_kept_with_none_and_is_not_an_anomaly(tmp_path):
    write(tmp_path, "parts_issues.csv",
          "issue_id,work_order_id,part_number,part_description,quantity,issued_at",
          "PI-1,,X-1,Seal,2,2025-01-10T09:00")
    result = PartsIssuesConnector().load(tmp_path)
    [issue] = result.records
    assert issue.work_order_id is None and issue.quantity == 2
    assert result.anomalies == []


def test_a_row_without_an_id_is_skipped_and_recorded(tmp_path):
    row = ",P-01,corrective,2025-01-10T08:00,,Seal leaking,,,"
    result = WorkOrdersConnector().load(write(tmp_path, "work_orders.csv", WO_HEADER, row))
    assert result.records == []
    [anomaly] = result.anomalies
    assert anomaly.kind == ANOMALY_ROW_SKIPPED and "line 2" in anomaly.detail


def test_a_sensor_reading_that_cannot_be_trusted_is_skipped_and_recorded(tmp_path):
    write(tmp_path, "sensor_readings.csv", "asset_id,measured_at,metric,value",
          "P-01,2025-01-10T08:00,pressure_bar,3.2",
          "P-01,2025-01-10T09:00,pressure_bar,high",
          "P-01,,pressure_bar,3.1")
    result = SensorReadingsConnector().load(tmp_path)
    assert [r.value for r in result.records] == [3.2]
    assert [a.kind for a in result.anomalies] == [
        ANOMALY_UNPARSEABLE_VALUE, ANOMALY_ROW_SKIPPED, ANOMALY_ROW_SKIPPED]


def test_a_missing_column_is_recorded_once_and_its_field_is_none_in_every_record(tmp_path):
    header = WO_HEADER.replace(",labor_hours", "")
    row = GOOD_WO.rsplit(",", 1)[0]
    result = WorkOrdersConnector().load(write(tmp_path, "work_orders.csv", header, row, row + "x"))
    assert all(w.labor_hours is None for w in result.records)
    assert [a.kind for a in result.anomalies].count(ANOMALY_MISSING_COLUMN) == 1


def test_an_unknown_column_and_an_overlong_row_are_recorded(tmp_path):
    result = WorkOrdersConnector().load(
        write(tmp_path, "work_orders.csv", WO_HEADER + ",shift", GOOD_WO + ",night,extra"))
    assert len(result.records) == 1
    assert sorted(a.kind for a in result.anomalies) == [ANOMALY_MALFORMED_ROW, ANOMALY_UNEXPECTED_COLUMN]


def test_a_file_with_a_byte_order_mark_reads_its_first_column(tmp_path):
    (tmp_path / "work_orders.csv").write_text(WO_HEADER + "\n" + GOOD_WO + "\n", encoding="utf-8-sig")
    result = WorkOrdersConnector().load(tmp_path)
    assert result.records[0].work_order_id == "WO-1"
    assert result.anomalies == []


def test_a_missing_source_file_is_recorded_and_contributes_no_records(tmp_path):
    result = SensorReadingsConnector().load(tmp_path)
    assert result.records == []
    assert [a.kind for a in result.anomalies] == [ANOMALY_SOURCE_MISSING]


def test_load_dataset_takes_data_observed_until_from_the_latest_timestamp_in_any_source(tmp_path):
    write(tmp_path, "assets.csv", "asset_id,asset_name,asset_type,location,installed_on",
          "P-01,Pump 1,pump,Plant,2030-01-01")  # a date, not a timestamp: ignored
    write(tmp_path, "work_orders.csv", WO_HEADER, GOOD_WO)
    write(tmp_path, "parts_issues.csv",
          "issue_id,work_order_id,part_number,part_description,quantity,issued_at",
          "PI-1,WO-1,X-1,Seal,1,2025-01-10T09:00")
    write(tmp_path, "sensor_readings.csv", "asset_id,measured_at,metric,value",
          "P-01,2025-03-01T00:00,pressure_bar,3.2")
    dataset = load_dataset(tmp_path)
    assert dataset.data_observed_until == datetime(2025, 3, 1)
    assert (len(dataset.assets), len(dataset.work_orders), len(dataset.parts_issues),
            len(dataset.sensor_readings)) == (1, 1, 1, 1)
    assert dataset.anomalies == []


def test_load_dataset_gathers_the_anomalies_of_every_source(tmp_path):
    write(tmp_path, "work_orders.csv", WO_HEADER, GOOD_WO, GOOD_WO)
    dataset = load_dataset(tmp_path)
    assert sorted((a.source, a.kind) for a in dataset.anomalies) == [
        ("assets", ANOMALY_SOURCE_MISSING),
        ("parts_issues", ANOMALY_SOURCE_MISSING),
        ("sensor_readings", ANOMALY_SOURCE_MISSING),
        ("work_orders", ANOMALY_DUPLICATE_ID),
    ]


def test_load_dataset_refuses_a_folder_that_does_not_exist(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_dataset(tmp_path / "nope")
