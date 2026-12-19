"""Connectors on small hand-written files: each rule in docs/model.md section 4, one test each."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mro_completeness.connectors import (
    AssetsConnector,
    PartsIssuesConnector,
    SensorReadingsConnector,
    WorkOrdersConnector,
    load_dataset,
)
from mro_completeness.linking import build_events
from mro_completeness.model import (
    ANOMALY_COMPLETED_BEFORE_REPORTED,
    ANOMALY_DUPLICATE_ID,
    ANOMALY_FUTURE_DATE,
    ANOMALY_IMPLAUSIBLE_VALUE,
    ANOMALY_DOUBLE_ENTRY,
    ANOMALY_MALFORMED_ROW,
    ANOMALY_MISSING_COLUMN,
    ANOMALY_MISSING_WORK_TYPE,
    ANOMALY_NOT_UTF8,
    ANOMALY_POSSIBLE_DOUBLE_ENTRY,
    ANOMALY_ROW_SKIPPED,
    ANOMALY_SENSOR_ERROR_VALUE,
    ANOMALY_SOURCE_MISSING,
    ANOMALY_STUCK_SENSOR,
    ANOMALY_TIME_ZONE_CONVERTED,
    ANOMALY_UNEXPECTED_COLUMN,
    ANOMALY_UNKNOWN_WORK_ORDER,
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
    row = "WO-1,P-01,corrective,2025-01-10T08:00,2025-01-10T08:00,Seal leaking,seal_leak,A. Tech,1"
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
          "P-01,Pump 1,pump,Plant,2025-06-01")  # a date, not a timestamp: ignored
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


def load_work_orders(folder: Path, *rows: str):
    return WorkOrdersConnector().load(write(folder, "work_orders.csv", WO_HEADER, *rows))


def test_the_moment_the_data_was_read_decides_what_counts_as_the_future(tmp_path):
    # A day of slack, so a time zone difference is never mistaken for the future.
    load_work_orders(tmp_path, GOOD_WO)  # reported 08:00 and completed 12:00 on 10 January
    write(tmp_path, "assets.csv", "asset_id,asset_name,asset_type,location,installed_on",
          "P-01,Pump 1,pump,Plant,2025-01-11")
    write(tmp_path, "parts_issues.csv",
          "issue_id,work_order_id,part_number,part_description,quantity,issued_at",
          "PI-1,WO-1,X-1,Seal,1,2025-01-10T11:00")
    write(tmp_path, "sensor_readings.csv", "asset_id,measured_at,metric,value",
          "P-01,2025-01-10T07:00,pressure_bar,3.2", "P-01,2025-01-10T11:00,pressure_bar,3.2")

    def future(read_at: datetime) -> list[tuple[str, str | None]]:
        dataset = load_dataset(tmp_path, read_at=read_at)
        return [(a.source, a.record_id) for a in dataset.anomalies if a.kind == ANOMALY_FUTURE_DATE]

    assert future(datetime(2025, 1, 10, 12, 0)) == []
    assert future(datetime(2025, 1, 9, 10, 0)) == [
        ("assets", "P-01"), ("work_orders", "WO-1"), ("parts_issues", "PI-1"), ("sensor_readings", None)]


def test_a_date_in_the_future_becomes_none_so_it_cannot_stretch_the_observed_period(tmp_path):
    load_work_orders(tmp_path, GOOD_WO.replace("2025-01-10T12:00", "2062-01-10T12:00"))
    dataset = load_dataset(tmp_path)
    assert dataset.work_orders[0].completed_at is None
    assert dataset.data_observed_until == datetime(2025, 1, 10, 8, 0)
    assert (ANOMALY_FUTURE_DATE, "WO-1") in kinds(dataset)


@pytest.mark.parametrize(("hours", "accepted"), [
    ("0", False), ("-2", False), ("0.1", True), ("200", True), ("200.5", False)])
def test_labor_hours_must_be_above_zero_and_at_most_200(tmp_path, hours, accepted):
    result = load_work_orders(tmp_path, GOOD_WO.replace(",3.5", f",{hours}"))
    assert result.records[0].labor_hours == (float(hours) if accepted else None)
    assert kinds(result) == ([] if accepted else [(ANOMALY_IMPLAUSIBLE_VALUE, "WO-1")])


def test_a_blank_work_type_is_recorded_because_the_job_drops_out_of_the_assessment(tmp_path):
    result = load_work_orders(tmp_path, GOOD_WO.replace("corrective", ""))
    assert result.records[0].work_type is None
    assert kinds(result) == [(ANOMALY_MISSING_WORK_TYPE, "WO-1")]
    assert result.anomalies[0].detail.startswith("line 2: work_type is empty")


@pytest.mark.parametrize(("change", "flagged"), [
    (("T08:00", "T10:00"), True),  # exactly 2 hours later
    (("T08:00", "T10:01"), False),
    (("P-01", "P-02"), False),
    (("Seal leaking", "Seal worn"), False),
])
def test_a_possible_double_entry_has_the_same_asset_and_symptom_within_two_hours(tmp_path, change, flagged):
    result = load_work_orders(tmp_path, GOOD_WO, GOOD_WO.replace("WO-1", "WO-2").replace(*change))
    assert len(result.records) == 2
    assert kinds(result) == ([(ANOMALY_POSSIBLE_DOUBLE_ENTRY, "WO-2")] if flagged else [])


@pytest.mark.parametrize("second_report", ["T08:30", "T09:00"])
def test_the_same_symptom_after_the_first_job_was_finished_is_a_new_failure_not_a_possible_double_entry(
    tmp_path, second_report
):
    first = GOOD_WO.replace("T12:00", "T08:30")
    result = load_work_orders(tmp_path, first, GOOD_WO.replace("WO-1", "WO-2").replace("T08:00", second_report))
    assert kinds(result) == []


def test_a_work_order_that_repeats_every_field_under_a_new_id_is_a_double_entry_of_the_first_row(tmp_path):
    copies = [GOOD_WO.replace("WO-1", new_id) for new_id in ("WO-9", "WO-1", "WO-5")]
    result = load_work_orders(tmp_path, *copies)
    assert len(result.records) == 3
    assert kinds(result) == [(ANOMALY_DOUBLE_ENTRY, "WO-1"), (ANOMALY_DOUBLE_ENTRY, "WO-5")]
    assert all("WO-9" in a.detail for a in result.anomalies)


@pytest.mark.parametrize("change", [
    ("T12:00", "T12:05"), ("seal_leak", "bearing_wear"), ("A. Tech", "B. Tech"), (",3.5", ",4")])
def test_one_different_field_makes_it_only_a_possible_double_entry(tmp_path, change):
    result = load_work_orders(tmp_path, GOOD_WO, GOOD_WO.replace("WO-1", "WO-2").replace(*change))
    assert kinds(result) == [(ANOMALY_POSSIBLE_DOUBLE_ENTRY, "WO-2")]


@pytest.mark.parametrize("blank", ["P-01", "corrective", "2025-01-10T08:00", "Seal leaking"])
def test_identical_rows_missing_a_field_that_identifies_the_job_are_not_a_double_entry(tmp_path, blank):
    row = GOOD_WO.replace(blank, "")
    result = load_work_orders(tmp_path, row, row.replace("WO-1", "WO-2"))
    assert ANOMALY_DOUBLE_ENTRY not in [a.kind for a in result.anomalies]


def test_only_an_exact_double_entry_is_left_out_of_the_events(tmp_path):
    exact = GOOD_WO.replace("WO-1", "WO-2")
    near = GOOD_WO.replace("WO-1", "WO-3").replace("T08:00", "T08:30")
    load_work_orders(tmp_path, GOOD_WO, exact, near)
    assert [e.work_order_id for e in build_events(load_dataset(tmp_path), 72, 90)] == ["WO-1", "WO-3"]


def test_two_real_failures_within_two_hours_both_count_without_a_warning(tmp_path):
    first = GOOD_WO.replace("T12:00", "T08:40")
    again = GOOD_WO.replace("WO-1", "WO-2").replace("T08:00", "T09:30")
    load_work_orders(tmp_path, first, again)
    dataset = load_dataset(tmp_path)
    assert [a for a in dataset.anomalies if a.source == "work_orders"] == []
    assert [e.work_order_id for e in build_events(dataset, 72, 90)] == ["WO-1", "WO-2"]


def test_a_repeated_id_around_a_possible_double_entry_never_flags_the_first_job(tmp_path):
    second = GOOD_WO.replace("WO-1", "WO-2").replace("T08:00", "T08:30")
    result = load_work_orders(tmp_path, GOOD_WO, second, GOOD_WO.replace("T08:00", "T09:00"))
    assert [k for k in kinds(result) if k[0] == ANOMALY_POSSIBLE_DOUBLE_ENTRY] == [
        (ANOMALY_POSSIBLE_DOUBLE_ENTRY, "WO-2")]


def test_a_part_booked_to_a_work_order_that_does_not_exist_is_kept_and_recorded(tmp_path):
    load_work_orders(tmp_path, GOOD_WO)
    write(tmp_path, "parts_issues.csv",
          "issue_id,work_order_id,part_number,part_description,quantity,issued_at",
          "PI-1,WO-1,X-1,Seal,1,2025-01-10T09:00", "PI-2,WO-7,X-1,Seal,1,2025-01-10T09:00")
    dataset = load_dataset(tmp_path)
    assert [p.work_order_id for p in dataset.parts_issues] == ["WO-1", "WO-7"]
    assert [a.record_id for a in dataset.anomalies if a.kind == ANOMALY_UNKNOWN_WORK_ORDER] == ["PI-2"]


def load_sensor_values(folder: Path, values: list[str]):
    start = datetime(2025, 1, 1)
    rows = [f"P-01,{(start + timedelta(hours=i)).isoformat()},pressure_bar,{v}" for i, v in enumerate(values)]
    return SensorReadingsConnector().load(
        write(folder, "sensor_readings.csv", "asset_id,measured_at,metric,value", *rows))


def test_sensor_error_codes_are_left_out_with_one_anomaly_for_all_of_them(tmp_path):
    result = load_sensor_values(tmp_path, ["3.1", "-999", "-999", "3.2"])
    assert [r.value for r in result.records] == [3.1, 3.2]
    assert kinds(result) == [(ANOMALY_SENSOR_ERROR_VALUE, "P-01")]
    assert "2 readings" in result.anomalies[0].detail


@pytest.mark.parametrize(("repeats", "stuck"), [(13, False), (14, True)])
def test_fourteen_identical_readings_in_a_row_are_left_out_as_a_stuck_sensor(tmp_path, repeats, stuck):
    result = load_sensor_values(tmp_path, ["3.1"] + ["4.0"] * repeats + ["3.2"])
    assert len(result.records) == (2 if stuck else 2 + repeats)
    assert kinds(result) == ([(ANOMALY_STUCK_SENSOR, "P-01")] if stuck else [])


@pytest.mark.parametrize("delimiter", [";", "\t"])
def test_semicolon_and_tab_separated_files_read_like_comma_separated_ones(tmp_path, delimiter):
    result = WorkOrdersConnector().load(write(
        tmp_path, "work_orders.csv", WO_HEADER.replace(",", delimiter), GOOD_WO.replace(",", delimiter)))
    assert result.records[0].labor_hours == 3.5
    assert result.anomalies == []


def test_a_file_in_windows_encoding_is_read_and_recorded(tmp_path):
    (tmp_path / "work_orders.csv").write_bytes(
        f"{WO_HEADER}\n{GOOD_WO.replace('A. Tech', 'J. Lefèvre')}\n".encode("cp1252"))
    result = WorkOrdersConnector().load(tmp_path)
    assert result.records[0].technician == "J. Lefèvre"
    assert kinds(result) == [(ANOMALY_NOT_UTF8, None)]


def test_times_with_a_zone_become_utc_so_they_compare_with_times_without_one(tmp_path):
    load_work_orders(tmp_path, GOOD_WO)
    write(tmp_path, "sensor_readings.csv", "asset_id,measured_at,metric,value",
          "P-01,2025-01-10T09:00+02:00,pressure_bar,3.2", "P-01,2025-01-10T08:00Z,pressure_bar,3.3")
    dataset = load_dataset(tmp_path)
    assert [r.measured_at for r in dataset.sensor_readings] == [
        datetime(2025, 1, 10, 7, 0), datetime(2025, 1, 10, 8, 0)]
    assert [k for k, _ in kinds(dataset)].count(ANOMALY_TIME_ZONE_CONVERTED) == 1
