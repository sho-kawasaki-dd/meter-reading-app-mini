"""5.8 の実行制御・再現性・通信・差分・共存をまとめて計測する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

if __package__:
    from .checker import evaluate
    from .coexistence_spike import result_failures
    from .problem import Assignment, ShiftProblem, ShiftRequest, SolveSummary
    from .scenario import build_standard_scenario
    from .solver_spike import new_solver, solve_direct
else:
    from checker import evaluate
    from coexistence_spike import result_failures
    from problem import Assignment, ShiftProblem, ShiftRequest, SolveSummary
    from scenario import build_standard_scenario
    from solver_spike import new_solver, solve_direct


def _assignment_digest(assignments: tuple[Assignment, ...]) -> str:
    rows = (
        f"{item.staff_id},{item.target_date.isoformat()},{item.shift_id}\n" for item in assignments
    )
    return hashlib.sha256("".join(rows).encode("utf-8")).hexdigest()


def _summary_record(problem: ShiftProblem, summary: SolveSummary) -> dict[str, object]:
    report = evaluate(problem, summary.assignments)
    return {
        "status": summary.status,
        "assignment_count": len(summary.assignments),
        "assignment_digest": _assignment_digest(summary.assignments),
        "objective_value": summary.objective_value,
        "business_objective": report.objective_value,
        "mandatory_checks_passed": report.is_valid,
        "score_consistent": (
            summary.score_breakdown == report.score
            if summary.score_breakdown is not None
            else False
        ),
        "first_solution_seconds": summary.first_solution_seconds,
        "solve_seconds": summary.elapsed_seconds,
        "model_build_seconds": summary.model_build_seconds,
        "wall_seconds": summary.wall_seconds,
    }


def _determinism_failures(result: dict[str, object]) -> list[str]:
    failures: list[str] = []
    if not result["same_assignment_within_os"]:
        failures.append("固定条件でも割当が試行ごとに変化しました")
    if not result["same_status_within_os"]:
        failures.append("固定条件でも求解状態が試行ごとに変化しました")
    trials = result["trials"]
    if not isinstance(trials, list):
        return [*failures, "決定性試験の試行結果の形式が不正です"]
    if not all(
        isinstance(trial, dict) and trial["mandatory_checks_passed"] and trial["score_consistent"]
        for trial in trials
    ):
        failures.append("決定性試験の一部が独立評価に失敗しました")
    if not all(
        isinstance(trial, dict) and trial["status"] in {"OPTIMAL", "FEASIBLE"} for trial in trials
    ):
        failures.append("決定性試験の一部で実行可能な解を得られませんでした")
    return failures


def determinism(
    *,
    trials: int = 5,
    max_deterministic_time: float = 10.0,
    time_limit_seconds: float = 20.0,
) -> dict[str, object]:
    if trials <= 0:
        raise ValueError("試行回数は 1 以上でなければなりません")
    problem = build_standard_scenario()
    records = []
    for trial in range(trials):
        summary = solve_direct(
            problem,
            workers=1,
            time_limit_seconds=time_limit_seconds,
            max_deterministic_time=max_deterministic_time,
            clear_objective=True,
            seed=problem.seed,
        )
        record = _summary_record(problem, summary)
        record["trial"] = trial + 1
        records.append(record)
    digests = {str(record["assignment_digest"]) for record in records}
    statuses = {str(record["status"]) for record in records}
    result: dict[str, object] = {
        "workers": 1,
        "random_seed": problem.seed,
        "max_deterministic_time": max_deterministic_time,
        "max_wall_time_seconds": time_limit_seconds,
        "same_assignment_within_os": len(digests) == 1,
        "same_status_within_os": len(statuses) == 1,
        "trials": records,
    }
    result["failures"] = _determinism_failures(result)
    result["passed"] = not result["failures"]
    return result


class _AuditState:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []
        self._lock = threading.Lock()

    def hook(self, event: str, args: tuple[object, ...]) -> None:
        if not (event.startswith("socket.") or event.startswith("urllib.")):
            return
        with self._lock:
            self.events.append(
                {
                    "event": event,
                    "arguments": repr(args),
                }
            )


def _windows_network_endpoints(process_id: int) -> list[dict[str, object]]:
    command = (
        "$p = "
        f"[int]{process_id}; "
        "$tcp = @(Get-NetTCPConnection -OwningProcess $p -ErrorAction SilentlyContinue | "
        "Select-Object LocalAddress,LocalPort,RemoteAddress,RemotePort,State); "
        "$udp = @(Get-NetUDPEndpoint -OwningProcess $p -ErrorAction SilentlyContinue | "
        "Select-Object LocalAddress,LocalPort); "
        "@{tcp=$tcp;udp=$udp} | ConvertTo-Json -Depth 5 -Compress"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        check=True,
        capture_output=True,
        text=True,
    )
    if not completed.stdout.strip():
        return []
    payload = json.loads(completed.stdout)
    endpoints = []
    for protocol, items in payload.items():
        if isinstance(items, dict):
            items = [items]
        endpoints.extend({"protocol": protocol, **item} for item in items or [])
    return endpoints


def network_audit(*, time_limit_seconds: float = 10.0) -> dict[str, object]:
    audit = _AuditState()
    sys.addaudithook(audit.hook)
    result: dict[str, object] = {}
    failure: BaseException | None = None

    def run() -> None:
        nonlocal failure
        try:
            problem = build_standard_scenario()
            summary = solve_direct(
                problem,
                workers=4,
                time_limit_seconds=time_limit_seconds,
                feasibility_first=True,
                seed=problem.seed,
            )
            result["solve"] = _summary_record(problem, summary)
        except BaseException as exc:
            failure = exc

    worker = threading.Thread(target=run, name="sh-phase0-network-audit")
    worker.start()
    samples: list[list[dict[str, object]]] = []
    while worker.is_alive():
        if os.name == "nt":
            samples.append(_windows_network_endpoints(os.getpid()))
        worker.join(0.2)
    if failure is not None:
        raise failure
    unique_endpoints = {
        json.dumps(endpoint, ensure_ascii=False, sort_keys=True)
        for sample in samples
        for endpoint in sample
    }
    result.update(
        {
            "python_socket_attempts": audit.events,
            "native_network_samples": len(samples),
            "native_network_endpoints": [json.loads(item) for item in sorted(unique_endpoints)],
            "native_network_inspection": (
                "Get-NetTCPConnection / Get-NetUDPEndpoint"
                if os.name == "nt"
                else "未実施 (Windows のランナーで TCP / UDP を確認)"
            ),
        }
    )
    return result


def _changed_problem(
    source: ShiftProblem,
    baseline_assignments: tuple[Assignment, ...] = (),
) -> tuple[ShiftProblem, dict[str, object]]:
    soft_requests = [
        request
        for request in source.requests
        if request.kind in {"rest", "desired_shift", "avoid_shift"}
    ]
    if len(soft_requests) < 3:
        raise RuntimeError("希望の変更対象が 3 件未満です")
    changed_by_id: dict[tuple[str, date, str, str | None], ShiftRequest] = {}
    for index, request in enumerate(soft_requests[:3]):
        target_date = request.target_date + timedelta(days=1)
        if target_date > source.business_dates[-1]:
            target_date = request.target_date - timedelta(days=1)
        changed_by_id[(request.staff_id, request.target_date, request.kind, request.shift_id)] = (
            replace(request, target_date=target_date, priority=3 - (index % 3))
        )
    requests = tuple(
        changed_by_id.get(
            (request.staff_id, request.target_date, request.kind, request.shift_id),
            request,
        )
        for request in source.requests
    )
    used_dates = {request.target_date for request in requests if request.staff_id == "staff-01"}
    baseline_by_date = {
        assignment.target_date: assignment.shift_id
        for assignment in baseline_assignments
        if assignment.staff_id == "staff-01"
    }
    working_shift_ids = {shift.id for shift in source.shift_kinds if shift.counts_as_work}
    absence_date = next(
        (
            day
            for day in source.business_dates
            if day not in used_dates and baseline_by_date.get(day) in working_shift_ids
        ),
        next(day for day in source.business_dates if day not in used_dates),
    )
    requests += (
        ShiftRequest(
            staff_id="staff-01",
            target_date=absence_date,
            kind="unavailable",
            priority=3,
        ),
    )
    return replace(source, requests=requests), {
        "changed_request_count": 3,
        "absence": {"staff_id": "staff-01", "date": absence_date.isoformat()},
    }


def _changed_cell_count(
    baseline: tuple[Assignment, ...],
    regenerated: tuple[Assignment, ...],
) -> int:
    before = {
        (assignment.staff_id, assignment.target_date): assignment.shift_id
        for assignment in baseline
    }
    after = {
        (assignment.staff_id, assignment.target_date): assignment.shift_id
        for assignment in regenerated
    }
    return sum(before[key] != after[key] for key in before.keys() & after.keys())


def differential_minimization(
    *,
    workers: int = 4,
    time_limit_seconds: float = 20.0,
    change_penalty: int = 1_000_000_000,
) -> dict[str, object]:
    problem = build_standard_scenario()
    baseline_summary = solve_direct(
        problem,
        workers=workers,
        time_limit_seconds=time_limit_seconds,
        clear_objective=True,
        seed=problem.seed,
    )
    if not baseline_summary.assignments:
        raise RuntimeError("差分比較の基準案を取得できませんでした")
    changed, changes = _changed_problem(problem, baseline_summary.assignments)
    affected_cells: set[tuple[str, date]] = set()
    for before, after in zip(
        problem.requests,
        changed.requests[:-1],
        strict=True,
    ):
        if before != after:
            affected_cells.add((before.staff_id, before.target_date))
            affected_cells.add((after.staff_id, after.target_date))
    affected_cells.add(
        (
            str(changes["absence"]["staff_id"]),
            date.fromisoformat(str(changes["absence"]["date"])),
        )
    )
    partial_hints = tuple(
        assignment
        for assignment in baseline_summary.assignments
        if (assignment.staff_id, assignment.target_date) not in affected_cells
    )
    variants = (
        ("no_hint", (), 0),
        ("hint", partial_hints, 0),
        ("hint_with_change_penalty", baseline_summary.assignments, change_penalty),
    )
    records = []
    for name, assignments, penalty in variants:
        summary = solve_direct(
            changed,
            workers=workers,
            time_limit_seconds=time_limit_seconds,
            clear_objective=name == "no_hint",
            feasibility_first=name == "hint",
            seed=problem.seed,
            baseline_assignments=assignments,
            change_penalty=penalty,
        )
        record = _summary_record(changed, summary)
        record.update(
            {
                "variant": name,
                "hint_cell_count": len(assignments),
                "change_penalty": penalty,
                "changed_cell_count": _changed_cell_count(
                    baseline_summary.assignments,
                    summary.assignments,
                ),
            }
        )
        records.append(record)
    return {
        "baseline": _summary_record(problem, baseline_summary),
        "changes": changes,
        "workers": workers,
        "time_limit_seconds": time_limit_seconds,
        "variants": records,
    }


def qt_thread_control(*, stop_after_seconds: float = 10.0) -> dict[str, object]:
    from PySide6.QtCore import QObject, QThread, QTimer, Signal
    from PySide6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    progress_events: list[dict[str, float | int]] = []
    heartbeat: list[float] = []
    heartbeat_started = time.perf_counter()
    solve_started: float | None = None
    stop_started: float | None = None
    stopped: bool = False

    class Bridge(QObject):
        started = Signal()
        progress = Signal(float, object, float)
        finished = Signal(object, object)

    class Worker(QThread):
        def __init__(self) -> None:
            super().__init__()
            self.solver = new_solver()
            self.bridge = Bridge()
            self.problem = build_standard_scenario()

        def run(self) -> None:
            try:
                summary = solve_direct(
                    self.problem,
                    workers=4,
                    time_limit_seconds=20.0,
                    feasibility_first=True,
                    seed=self.problem.seed,
                    progress_consumer=lambda item: self.bridge.progress.emit(
                        item.elapsed_seconds,
                        item.objective_value,
                        item.objective_bound,
                    ),
                    solve_started_consumer=self.bridge.started.emit,
                    solver=self.solver,
                )
                self.bridge.finished.emit(summary, None)
            except BaseException as exc:
                self.bridge.finished.emit(None, exc)

    worker = Worker()

    def on_started() -> None:
        nonlocal solve_started
        solve_started = time.perf_counter()
        QTimer.singleShot(int(stop_after_seconds * 1000), request_stop)

    def request_stop() -> None:
        nonlocal stop_started, stopped
        stop_started = time.perf_counter()
        worker.solver.stop_search()
        stopped = True

    summary: SolveSummary | None = None
    failure: BaseException | None = None

    def on_progress(
        elapsed_seconds: float,
        objective_value: int,
        objective_bound: float,
    ) -> None:
        progress_events.append(
            {
                "elapsed_seconds": elapsed_seconds,
                "objective_value": objective_value,
                "objective_bound": objective_bound,
            }
        )

    def on_finished(result: SolveSummary | None, error: BaseException | None) -> None:
        nonlocal summary, failure
        summary = result
        failure = error
        application.quit()

    heartbeat_timer = QTimer()
    heartbeat_timer.setInterval(10)
    heartbeat_timer.timeout.connect(
        lambda: heartbeat.append(time.perf_counter() - heartbeat_started)
    )
    worker.bridge.started.connect(on_started)
    worker.bridge.progress.connect(on_progress)
    worker.bridge.finished.connect(on_finished)
    worker.start()
    heartbeat_timer.start()
    application.exec()
    heartbeat_timer.stop()
    worker.wait()
    if failure is not None:
        raise failure
    if summary is None or solve_started is None or stop_started is None:
        raise RuntimeError("Qt スレッド試験の結果を取得できませんでした")
    intervals = [
        current - previous for previous, current in zip(heartbeat, heartbeat[1:], strict=False)
    ]
    return {
        "stop_requested": stopped,
        "stop_after_seconds": stop_after_seconds,
        "stop_completion_seconds": time.perf_counter() - stop_started,
        "first_solution_seconds": summary.first_solution_seconds,
        "progress_event_count": len(progress_events),
        "progress_events": progress_events,
        "heartbeat_count": len(heartbeat),
        "heartbeat_interval_max_seconds": max(intervals, default=0.0),
        "heartbeat_interval_average_seconds": (
            sum(intervals) / len(intervals) if intervals else 0.0
        ),
        "summary": _summary_record(worker.problem, summary),
    }


def coexistence(*, output_dir: Path) -> dict[str, object]:
    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, object]] = []
    root = Path(__file__).resolve().parents[2]
    for index, order in enumerate(
        ("qt,weasyprint,solver", "solver,weasyprint,qt"),
        start=1,
    ):
        output = output_dir / f"coexistence-{index}.json"
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "prototypes.sh_phase0.coexistence_spike",
                "--order",
                order,
                "--output",
                str(output),
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"共存確認 ({order}) が失敗しました: {completed.stderr.strip()}")
        payload = json.loads(output.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError(f"共存確認 ({order}) の結果形式が不正です")
        failures = result_failures(payload)
        if failures:
            raise RuntimeError(f"共存確認 ({order}) の検証に失敗しました: {'、'.join(failures)}")
        results.append(payload)
    return {
        "orders": results,
        "isolated_processes": True,
        "same_dll_result": results[0].get("loaded_native_modules")
        == results[1].get("loaded_native_modules"),
    }


def _all_check_failures(result: dict[str, object]) -> list[str]:
    failures = []
    qt_thread = result["qt_thread"]
    determinism_result = result["determinism"]
    network = result["network"]
    differential = result["differential_minimization"]
    coexistence_result = result["coexistence"]
    if not isinstance(qt_thread, dict):
        return ["Qt スレッド結果の形式が不正です"]
    if not qt_thread["progress_events"] or not qt_thread["summary"]["mandatory_checks_passed"]:
        failures.append("Qt の途中解通知または中断時の独立評価に失敗しました")
    if not isinstance(determinism_result, dict):
        return [*failures, "決定性結果の形式が不正です"]
    failures.extend(_determinism_failures(determinism_result))
    if not isinstance(network, dict):
        return [*failures, "通信監視結果の形式が不正です"]
    if network["python_socket_attempts"] or (
        os.name == "nt" and network["native_network_endpoints"]
    ):
        failures.append("求解中の外部通信が検出されました")
    if not isinstance(differential, dict):
        return [*failures, "差分比較結果の形式が不正です"]
    variants = {
        variant["variant"]: variant
        for variant in differential["variants"]
        if isinstance(variant, dict)
    }
    if len(variants) != 3 or not all(
        variant["mandatory_checks_passed"] and variant["score_consistent"]
        for variant in variants.values()
    ):
        failures.append("差分比較の全方式が独立評価に合格していません")
    elif (
        variants["hint_with_change_penalty"]["changed_cell_count"]
        >= variants["hint"]["changed_cell_count"]
    ):
        failures.append("変更罰則により変更セル数が減りませんでした")
    if not isinstance(coexistence_result, dict):
        return [*failures, "共存結果の形式が不正です"]
    orders = coexistence_result["orders"]
    if coexistence_result.get("isolated_processes") is not True:
        failures.append("読込順を独立プロセスで確認できませんでした")
    if not isinstance(orders, list) or len(orders) != 2:
        failures.append("2 通りの読込順を記録できませんでした")
    else:
        order_failures = [
            failure
            for order in orders
            if isinstance(order, dict)
            for failure in result_failures(order)
        ]
        if order_failures:
            failures.extend(order_failures)
    return failures


def all_checks(
    output_dir: Path,
    *,
    short: bool = False,
) -> dict[str, object]:
    if short:
        deterministic = determinism(
            trials=2,
            max_deterministic_time=0.25,
            time_limit_seconds=5.0,
        )
        differential = differential_minimization(time_limit_seconds=2.0)
        thread_control = qt_thread_control(stop_after_seconds=1.0)
    else:
        deterministic = determinism()
        differential = differential_minimization()
        thread_control = qt_thread_control()
    result = {
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
        },
        "qt_thread": thread_control,
        "determinism": deterministic,
        "network": network_audit(),
        "differential_minimization": differential,
        "coexistence": coexistence(output_dir=output_dir),
    }
    failures = [] if short else _all_check_failures(result)
    result["failures"] = failures
    result["passed"] = not failures
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "additional.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "check",
        choices=("qt-thread", "determinism", "network", "differential", "coexistence", "all"),
        default="all",
        nargs="?",
    )
    parser.add_argument("--short", action="store_true")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("prototypes/sh_phase0/out/additional"),
    )
    args = parser.parse_args()
    if args.check == "qt-thread":
        result: dict[str, object] = qt_thread_control(
            stop_after_seconds=1.0 if args.short else 10.0
        )
    elif args.check == "determinism":
        result = determinism(
            trials=2 if args.short else 5,
            max_deterministic_time=0.25 if args.short else 10.0,
            time_limit_seconds=5.0 if args.short else 20.0,
        )
    elif args.check == "network":
        result = network_audit(time_limit_seconds=1.0 if args.short else 10.0)
    elif args.check == "differential":
        result = differential_minimization(time_limit_seconds=2.0 if args.short else 20.0)
    elif args.check == "coexistence":
        result = coexistence(output_dir=args.output_dir)
    else:
        result = all_checks(args.output_dir, short=args.short)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / f"{args.check}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.check in {"determinism", "all"} and not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
