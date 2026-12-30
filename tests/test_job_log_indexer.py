import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.models import Host, Job
from backend.services import ansible_runner, job_log_indexer


def _test_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


class JobLogDocumentTests(unittest.TestCase):
    def test_snapshot_loads_only_recent_jobs_and_latest_for_older_hosts(self):
        with _test_session_factory()() as db:
            db.add_all([Host(hostname="active"), Host(hostname="older"), Host(hostname="new")])
            db.add(Job(job_id="oldest", playbook="scan", status="failed", target_hosts="older"))
            db.add_all(Job(job_id=f"scan-{i}", playbook="scan", status="success", target_hosts="active")
                       for i in range(250))
            db.commit()
            loaded = []
            event.listen(db, "loaded_as_persistent", lambda _, row: loaded.append(row.job_id)
                         if isinstance(row, Job) else None)
            text = "\n".join(d.text for d in job_log_indexer.build_fleet_snapshot_documents(db))
            self.assertIn("job_id=oldest", text)
            self.assertIn("new: no completed job", text)
            self.assertIn("job_id=scan-249", text)
            self.assertNotIn("job_id=scan-229", text)
            self.assertLessEqual(len(loaded), job_log_indexer.RECENT_JOB_COUNT + 1)

    def test_job_documents_redact_key_and_ansible_credential_assignments(self):
        for name in ("SECRET_KEY", "HOST_SECRET_KEY", "ansible_become_pass", "ansible_ssh_pass", "ssh_passphrase"):
            with self.subTest(name=name):
                job = Job(
                    job_id="credential-job", playbook="host_facts.yml", status="failed",
                    error_summary=f'{name}="summary credential"',
                    output_log=f'{name}="log credential"\nTask failed: connection refused',
                )
                text = "\n".join(document.text for document in job_log_indexer.build_job_documents(job))
                self.assertNotIn("summary credential", text)
                self.assertNotIn("log credential", text)
                self.assertIn("Task failed: connection refused", text)

    def test_job_documents_include_terminal_metadata_and_redact_common_secrets(self):
        now = datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc)
        job = Job(
            job_id="failed-job",
            playbook="driver_upgrade.yml",
            target_hosts="dgx-01",
            status="failed",
            started_at=now - timedelta(minutes=2),
            finished_at=now,
            duration_seconds=120,
            triggered_by="admin",
            error_summary="Authorization: Bearer abc123",
            recap="dgx-01 : ok=2 failed=1",
            output_log='password="fleet secret"\n-----BEGIN ' + 'PRIVATE KEY-----\nabc\n-----END ' + 'PRIVATE KEY-----',
        )

        documents = job_log_indexer.build_job_documents(job)
        text = "\n".join(document.text for document in documents)

        self.assertIn("Terminal status: failed", text)
        self.assertIn("driver_upgrade.yml", text)
        self.assertIn("dgx-01", text)
        self.assertNotIn("abc123", text)
        self.assertNotIn("fleet secret", text)
        self.assertNotIn("BEGIN " + "PRIVATE KEY", text)
        self.assertIn("***REDACTED***", text)

    def test_fleet_snapshot_uses_newest_completed_job_for_each_host(self):
        sessions = _test_session_factory()
        db = sessions()
        now = datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc)
        db.add_all(
            [
                Host(hostname="dgx-01", status="online", last_seen=now),
                Host(hostname="dgx-02", status="unknown"),
                Host(hostname="dgx-03", status="unknown"),
                Job(
                    job_id="older-failure",
                    playbook="preflight_check.yml",
                    target_hosts="dgx-01,dgx-02",
                    status="failed",
                    created_at=now - timedelta(hours=3),
                    finished_at=now - timedelta(hours=3),
                ),
                Job(
                    job_id="newer-success",
                    playbook="host_facts.yml",
                    target_hosts="dgx-01",
                    status="success",
                    created_at=now - timedelta(hours=2),
                    finished_at=now - timedelta(hours=2),
                    outcomes_json=json.dumps([{"hostname": "dgx-01", "status": "success"}]),
                ),
                Job(
                    job_id="newest-cancel",
                    playbook="driver_upgrade.yml",
                    target_hosts="dgx-02",
                    status="cancelled",
                    created_at=now - timedelta(hours=1),
                    finished_at=now - timedelta(hours=1),
                    outcomes_json=json.dumps([{"hostname": "dgx-02", "status": "cancelled"}]),
                ),
            ]
        )
        db.commit()

        text = "\n".join(
            document.text
            for document in job_log_indexer.build_fleet_snapshot_documents(db)
        )
        db.close()

        self.assertIn("cancelled=1, failed=0, success=1, unknown=0, no completed job=1", text)
        self.assertIn("dgx-01: latest job=success", text)
        self.assertIn("job_id=newer-success", text)
        self.assertIn("dgx-02: latest job=cancelled", text)
        self.assertIn("dgx-03: no completed job", text)
        self.assertNotIn("dgx-01: latest job=failed", text)

    def test_mixed_scan_snapshot_keeps_device_outcomes_separate_from_job_status(self):
        sessions = _test_session_factory()
        with sessions() as db:
            db.add_all([Host(hostname=name) for name in ("node", "node-01", "robot", "legacy")])
            db.add(Job(
                job_id="mixed-scan", playbook="host_facts.yml", status="partial",
                target_hosts="node,node-01,robot", triggered_by="Automatic hourly scan",
                error_summary="One or more devices did not complete",
                outcomes_json=json.dumps([
                    {"hostname": "node", "status": "success"},
                    {"hostname": "node-01", "status": "unreachable", "detail": "SSH connection failed password=sentinel"},
                    {"hostname": "robot", "status": "verification_failed", "detail": "Scan report missing"},
                ]),
            ))
            db.add(Job(job_id="legacy", playbook="host_facts.yml", status="failed", target_hosts="legacy"))
            db.commit()
            text = "\n".join(d.text for d in job_log_indexer.build_fleet_snapshot_documents(db))

        self.assertIn("node: latest job=partial; device outcome=success;", text)
        self.assertIn("node-01: latest job=partial; device outcome=unreachable;", text)
        self.assertIn("robot: latest job=partial; device outcome=verification_failed;", text)
        self.assertIn("legacy: latest job=failed; device outcome=unknown;", text)
        self.assertIn("failed=0, success=1, unknown=1, unreachable=1, verification_failed=1", text)
        self.assertIn("Hosts whose latest device outcome was unreachable: node-01", text)
        self.assertIn("Hosts whose latest device outcome was unknown: legacy", text)
        self.assertNotIn("sentinel", text)
        node_line = next(line for line in text.splitlines() if line.startswith("- node:"))
        self.assertNotIn("One or more devices did not complete", node_line)

    def test_job_documents_include_redacted_per_device_results_without_a_recap(self):
        job = Job(
            job_id="mixed-scan", playbook="host_facts.yml", status="partial",
            target_hosts="node,robot", outcomes_json=json.dumps([
                {"hostname": "node", "status": "success"},
                {"hostname": "robot", "status": "unreachable", "detail": "api_key=sentinel"},
            ]),
        )
        text = "\n".join(d.text for d in job_log_indexer.build_job_documents(job))
        self.assertIn("Per-device outcomes:", text)
        self.assertIn('"hostname": "node", "status": "success"', text)
        self.assertIn('"hostname": "robot", "status": "unreachable"', text)
        self.assertNotIn("sentinel", text)


class CompletedJobIngestionTests(unittest.TestCase):
    def test_lookup_batches_first_chunk_keys_and_reads_recent_writes(self):
        collection = MagicMock()
        vector = MagicMock(params={"dim": 128})
        vector.name = "vector"
        collection.schema.fields = [vector]
        collection.query.side_effect = [[{"job_id": "a"}], [{"job_id": "c"}]]
        with (
            patch.object(job_log_indexer, "_connect"),
            patch.object(job_log_indexer.settings, "embed_dim", 128),
            patch.object(job_log_indexer, "INDEX_LOOKUP_BATCH_SIZE", 2),
            patch("pymilvus.utility.has_collection", return_value=True),
            patch("pymilvus.Collection", return_value=collection),
        ):
            indexed = job_log_indexer._indexed_job_ids(["a", "b", "c"])
        self.assertEqual(indexed, {"a", "c"})
        queries = [call.kwargs for call in collection.query.call_args_list]
        self.assertEqual([q["expr"] for q in queries], ['id in ["job-a-0001", "job-b-0001"]', 'id in ["job-c-0001"]'])
        self.assertTrue(all(q["consistency_level"] == "Strong" for q in queries))

    def test_reconcile_only_reads_missing_logs_and_refreshes_snapshot(self):
        sessions = _test_session_factory()
        with sessions() as db:
            for name, status in (("existing", "success"), ("missing", "failed"), ("active", "running")):
                db.add(Job(job_id=name, playbook="scan", status=status, output_log=f"output-{name}"))
            db.commit()
        loaded = []

        @event.listens_for(sessions, "loaded_as_persistent")
        def record_logs(_, row):
            if isinstance(row, Job) and "output_log" in vars(row):
                loaded.append(row.job_id)

        writes = []
        with (
            patch.object(job_log_indexer, "SessionLocal", sessions),
            patch.object(job_log_indexer, "_embedding_api_configured", return_value=True),
            patch.object(job_log_indexer, "_indexed_job_ids", return_value={"existing"}),
            patch.object(job_log_indexer, "_index_documents", side_effect=writes.append),
        ):
            self.assertEqual(job_log_indexer.reconcile_terminal_jobs(), 1)
        self.assertEqual(loaded, ["missing"])
        self.assertEqual([batch[0].job_id for batch in writes], ["missing", job_log_indexer.SNAPSHOT_JOB_ID])
        self.assertIn("output-missing", writes[0][0].text)

    def test_index_inspection_failure_does_not_reembed_history(self):
        sessions = _test_session_factory()
        with sessions() as db:
            db.add(Job(job_id="existing", playbook="scan", status="success"))
            db.commit()
        with (
            patch.object(job_log_indexer, "SessionLocal", sessions),
            patch.object(job_log_indexer, "_embedding_api_configured", return_value=True),
            patch.object(job_log_indexer, "_connect", side_effect=TimeoutError),
            patch.object(job_log_indexer, "_index_documents") as write,
        ):
            with self.assertRaises(TimeoutError):
                job_log_indexer.reconcile_terminal_jobs()
            write.assert_not_called()

    def test_job_writes_leave_segment_sealing_to_milvus(self):
        collection = MagicMock()
        with (
            patch.object(job_log_indexer, "_embed_texts", return_value=[[1.0]]),
            patch.object(job_log_indexer, "_get_or_create_collection", return_value=collection),
        ):
            job_log_indexer._index_documents(job_log_indexer.build_job_documents(
                Job(job_id="test", playbook="scan", status="success")))
        collection.upsert.assert_called_once()
        collection.flush.assert_not_called()
        collection.load.assert_not_called()

    def test_failed_job_is_sent_to_index_with_fleet_snapshot(self):
        self.assert_job_is_indexed("failed")

    def test_partial_job_is_sent_to_index_with_fleet_snapshot(self):
        self.assert_job_is_indexed("partial")

    def assert_job_is_indexed(self, status):
        sessions = _test_session_factory()
        db = sessions()
        now = datetime(2026, 8, 5, 12, 0, tzinfo=timezone.utc)
        db.add(Host(hostname="dgx-01", status="unknown"))
        db.add(
            Job(
                job_id="failed-job",
                playbook="preflight_check.yml",
                target_hosts="dgx-01",
                status=status,
                finished_at=now,
                created_at=now,
                output_log="fatal: host unreachable",
            )
        )
        db.commit()
        captured = []

        with (
            patch.object(job_log_indexer, "SessionLocal", sessions),
            patch.object(
                job_log_indexer, "_embedding_api_configured", return_value=True
            ),
            patch.object(
                job_log_indexer, "_index_documents", side_effect=captured.append
            ),
        ):
            indexed = job_log_indexer.ingest_completed_job("failed-job")
        db.close()

        self.assertTrue(indexed)
        self.assertEqual(len(captured), 1)
        self.assertIn(f"Terminal status: {status}", '\n'.join(document.text for document in captured[0]))
        self.assertIn(f"latest job={status}", '\n'.join(document.text for document in captured[0]))
        self.assertTrue(
            any(document.job_id == "failed-job" for document in captured[0])
        )
        self.assertTrue(
            any(
                document.job_id == job_log_indexer.SNAPSHOT_JOB_ID
                for document in captured[0]
            )
        )


class RunnerIngestionHookTests(unittest.IsolatedAsyncioTestCase):
    async def test_runner_indexes_a_failed_terminal_outcome(self):
        sessions = _test_session_factory()
        db = sessions()
        db.add(Host(hostname="dgx-01", ansible_user="fleet", facts_stale=False, discovered_at=datetime.now(timezone.utc)))
        db.commit()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch.object(ansible_runner, "SessionLocal", sessions),
                patch.object(ansible_runner.settings, "data_dir", root),
                patch.object(ansible_runner, "_run_playbook_streaming", return_value=2),
                patch.object(
                    ansible_runner.job_log_indexer,
                    "ingest_completed_job",
                    return_value=True,
                ) as ingest,
            ):
                job_id = await ansible_runner.run_playbook(
                    db,
                    "preflight_check.yml",
                    hosts=["dgx-01"],
                )
                for _ in range(100):
                    if ingest.called:
                        break
                    await asyncio.sleep(0.01)

        db.expire_all()
        job = db.query(Job).filter(Job.job_id == job_id).one()
        db.close()

        self.assertEqual(job.status, "failed")
        ingest.assert_called_once_with(job_id)


if __name__ == "__main__":
    unittest.main()
