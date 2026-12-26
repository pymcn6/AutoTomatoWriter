"""安全回归：规划版本、删除/取消栅栏、活动任务互斥与发布结果对账。"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from app.db import init_db
from app.errors import ServiceError
from app.main import create_app
from app.models import (
    Book,
    Chapter,
    Job,
    JobEvent,
    Publication,
    PublicationReceipt,
    plan_input_digest,
    utcnow,
)
from app.worker import build_publication
import test_worker as tw


def build_disabled(
    settings: Any,
    world: tw.FanqieWorld | None = None,
    wc: tw.FakeWordCount | None = None,
    llm: Any = None,
    fanqie_factory: Any = None,
):
    world = world or tw.FanqieWorld()
    wc = wc or tw.FakeWordCount(factor=1.1)
    factory = fanqie_factory or (lambda rules, credentials: tw.StubFanqie(world))
    return create_app(
        settings,
        llm_service=llm,
        fanqie_factory=factory,
        word_count_service=wc,
        worker_enabled=False,
        worker_poll_interval=0.02,
    )


def seed_current_plan(
    app: Any,
    book_id: int,
    total: int,
    *,
    chapter_status: str = "completed",
) -> tuple[str, list[int]]:
    with app.state.session_factory() as db:
        book = db.get(Book, book_id)
        assert book is not None
        book.total_chapters = total
        book.outline_json = {
            "chapters": [
                {"chapterNumber": number, "title": f"旧规划第{number}章"}
                for number in range(1, total + 1)
            ]
        }
        book.writing_plan_json = {}
        book.plan_md = "# 测试规划"
        book.plan_approved = True
        book.status = "writing"
        book.plan_input_hash = plan_input_digest(book)
        db.flush()
        chapter_ids: list[int] = []
        for number in range(1, total + 1):
            chapter = Chapter(
                book_id=book_id,
                chapter_number=number,
                title=f"旧规划第{number}章",
                file_name=f"04-正文/第{number:02d}章.md",
                plan_json={"chapterNumber": number},
                status=chapter_status,
                content_md=(
                    f"## 正文\n\n旧设定第{number}章正文。"
                    if chapter_status == "completed"
                    else None
                ),
                word_count=1500 if chapter_status == "completed" else 0,
                word_count_pass=chapter_status == "completed",
            )
            db.add(chapter)
            db.flush()
            chapter_ids.append(chapter.id)
        hash_value = book.plan_input_hash
        db.commit()
        return hash_value, chapter_ids


def test_shrinking_total_chapters_invalidates_old_plan_and_old_chapters(tmp_path: Path) -> None:
    settings = tw.make_settings(tmp_path)
    app = build_disabled(settings)
    with TestClient(app) as client:
        tw.login(client, settings)
        book = tw.create_book(
            client, title="七章旧规划", total_chapters=7, auto_publish=False
        )
        book_id = book["id"]
        old_hash, _ = seed_current_plan(app, book_id, 7)
        with app.state.session_factory() as db:
            old_job = Job(
                book_id=book_id,
                status="completed",
                plan_approved=True,
                plan_input_hash=old_hash,
                auto_publish=False,
            )
            db.add(old_job)
            db.commit()
            old_job_id = old_job.id

        response = client.patch(
            f"/api/books/{book_id}",
            json={"total_chapters": 5, "core_hook": "缩减为五章后的新核心悬念"},
            headers=tw.H,
        )
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["total_chapters"] == 5
        assert detail["chapters"] == []

        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            assert row is not None
            assert row.core_hook == "缩减为五章后的新核心悬念"
            assert row.plan_input_hash is None
            assert row.plan_input_hash != old_hash
            assert row.plan_approved is False
            assert row.outline_json is None
            assert row.writing_plan_json is None
            assert db.scalars(select(Chapter).where(Chapter.book_id == book_id)).all() == []
            old_job = db.get(Job, old_job_id)
            assert old_job is not None
            assert old_job.plan_approved is False and old_job.plan_input_hash is None


def test_worker_rejects_old_plan_and_chapters_after_unmediated_shrink(tmp_path: Path) -> None:
    settings = tw.make_settings(tmp_path)
    world = tw.FanqieWorld()
    app = build_disabled(settings, world)
    with TestClient(app) as client:
        tw.login(client, settings)
        book = tw.create_book(
            client, title="旧规划失效", total_chapters=7, auto_publish=True
        )
        book_id = book["id"]
        old_hash, _ = seed_current_plan(app, book_id, 7)
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            assert row is not None
            # 绕过 API 直接缩减章数，模拟旧版本写入或异常中断留下的不一致状态。
            row.total_chapters = 5
            job = Job(
                book_id=book_id,
                status="queued",
                plan_approved=True,
                plan_input_hash=old_hash,
                auto_publish=True,
            )
            db.add(job)
            db.flush()
            chapter7 = db.scalar(
                select(Chapter).where(
                    Chapter.book_id == book_id, Chapter.chapter_number == 7
                )
            )
            assert chapter7 is not None
            publication = build_publication(row, chapter7, job_id=job.id)
            db.add(publication)
            db.commit()
            job_id, publication_id = job.id, publication.id

        worker = app.state.worker
        claimed_job = worker._claim_next_job()
        assert claimed_job == job_id
        with app.state.session_factory() as db:
            job = db.get(Job, job_id)
            row = db.get(Book, book_id)
            assert job is not None and row is not None
            assert job.status == "running"
            assert job.plan_approved is False and job.plan_input_hash is None
            assert row.plan_approved is False and row.status == "planning"

        # 第 7 章已超出总章数且旧规划不一致，发布循环必须在调用远端前取消它。
        assert worker._claim_next_publication() is None
        with app.state.session_factory() as db:
            publication = db.get(Publication, publication_id)
            assert publication is not None
            assert publication.status == "cancelled"
            assert publication.error_code == "CHAPTER_NOT_IN_CURRENT_PLAN"
            assert publication.attempts == 0
        assert world.calls == []

        # 规划入口会先清理所有旧章节/旧规划，再尝试按新设定重新规划。
        with pytest.raises(ServiceError) as error:
            asyncio.run(worker._ensure_plan(job_id))
        assert error.value.code == "MODEL_NOT_CONFIGURED"
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            assert row is not None
            assert row.plan_input_hash is None and row.outline_json is None
            assert row.plan_approved is False
            assert db.scalars(select(Chapter).where(Chapter.book_id == book_id)).all() == []
            assert db.get(Publication, publication_id) is None
    assert world.calls == []


def test_paused_job_allows_safe_save_changes_without_losing_written_chapter(
    tmp_path: Path,
) -> None:
    settings = tw.make_settings(tmp_path)
    app = build_disabled(settings)
    with TestClient(app) as client:
        tw.login(client, settings)
        book = tw.create_book(
            client, title="暂停保存测试", total_chapters=3, auto_publish=True
        )
        book_id = book["id"]
        old_hash, chapter_ids = seed_current_plan(app, book_id, 3)
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            assert row is not None
            row.status = "paused"
            # 已经发布过正文也不会阻止暂停时调整后续篇幅参数。
            row.fanqie_book_id = "remote-book-keeps-published-chapters"
            job = Job(
                book_id=book_id,
                status="paused",
                plan_approved=True,
                plan_input_hash=old_hash,
                auto_publish=True,
                current_chapter=1,
                current_stage="已暂停",
            )
            db.add(job)
            db.commit()
            job_id = job.id

        # 会影响已批准规划结构的字段不能借暂停绕过版本栅栏，且失败请求零写入。
        for locked_change in (
            {"title": "新标题仍保留旧章节"},
            {"total_chapters": 4},
            {"sign_pattern": "0"},
            {"extra_notes": "暂停时补写设定"},
        ):
            blocked = client.patch(
                f"/api/books/{book_id}", headers=tw.H, json=locked_change
            )
            assert blocked.status_code == 409, blocked.text
            assert tw.error_of(blocked)["code"] == "PLAN_LOCKED_WHILE_PAUSED"
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            job = db.get(Job, job_id)
            assert row is not None and job is not None
            assert row.title == "暂停保存测试" and row.total_chapters == 3
            assert row.sign_pattern == "1" and row.extra_notes == ""
            assert row.plan_input_hash == old_hash and row.plan_approved is True
            assert job.plan_approved is True and job.plan_input_hash == old_hash
            assert db.scalars(
                select(Chapter).where(Chapter.book_id == book_id)
            ).all()

        # 与生产场景相同的整表提交：只改了每章最低字数和平台发布信息（其余
        # 规划字段随全量表单回传但值未变）。暂停中应保存成功并保留首章。
        payload = {
            "title": "暂停保存测试",
            "total_chapters": 3,
            "sign_pattern": "1",
            "min_words_per_chapter": 800,
            "auto_publish": False,
            "platform_category_id": "751",
            "platform_category_name": "悬疑灵异",
            "platform_labels": [
                {
                    "id": "1001",
                    "name": "灵气复苏",
                    "group_id": "4",
                    "group_name": "情节",
                },
                {
                    "id": "1002",
                    "name": "规则怪谈",
                    "group_id": "2",
                    "group_name": "世界观",
                },
            ],
            "platform_protagonist_1": "林浙",
            "platform_protagonist_2": "",
        }
        saved = client.patch(f"/api/books/{book_id}", headers=tw.H, json=payload)
        assert saved.status_code == 200, saved.text
        detail = saved.json()
        assert detail["status"] == "paused"
        assert detail["min_words_per_chapter"] == 800
        assert detail["auto_publish"] is False
        assert detail["platform_category_id"] == "751"
        assert detail["platform_category_name"] == "悬疑灵异"
        assert [item["name"] for item in detail["platform_labels"]] == [
            "灵气复苏",
            "规则怪谈",
        ]
        assert detail["platform_protagonist_1"] == "林浙"
        assert detail["platform_protagonist_2"] == ""
        assert detail["plan_approved"] is True
        assert [chapter["chapter_number"] for chapter in detail["chapters"]] == [
            1,
            2,
            3,
        ]

        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            job = db.get(Job, job_id)
            assert row is not None and job is not None
            new_hash = plan_input_digest(row)
            assert new_hash != old_hash
            assert row.plan_input_hash == new_hash
            assert row.plan_approved is True and row.outline_json is not None
            assert job.status == "paused" and job.auto_publish is False
            assert job.plan_approved is True and job.plan_input_hash == new_hash
            chapters = db.scalars(
                select(Chapter)
                .where(Chapter.book_id == book_id)
                .order_by(Chapter.chapter_number.asc())
            ).all()
            assert [chapter.id for chapter in chapters] == chapter_ids
            assert chapters[0].status == "completed"
            assert "旧设定第1章正文" in (chapters[0].content_md or "")
            assert db.scalars(
                select(Publication).where(Publication.book_id == book_id)
            ).all() == []

        # 纯平台信息修改无需再次重锚，也不能改变规划或章节。
        label_only = client.patch(
            f"/api/books/{book_id}",
            headers=tw.H,
            json={
                "platform_labels": [
                    {"id": "1001", "name": "灵气复苏", "group_id": "4"}
                ]
            },
        )
        assert label_only.status_code == 200, label_only.text
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            job = db.get(Job, job_id)
            assert row is not None and job is not None
            assert row.plan_input_hash == new_hash and row.plan_approved is True
            assert job.plan_input_hash == new_hash and job.plan_approved is True
            assert len(row.chapters) == 3

        # 继续后立即恢复活动任务写栅栏；后台领取任务必须沿用已重锚的审批，
        # 而不是把刚保存的篇幅调整当作设定变更而重新规划或停成待处理。
        resumed = client.post(f"/api/jobs/{job_id}/resume", headers=tw.H)
        assert resumed.status_code == 200 and resumed.json()["status"] == "queued"
        while_running = client.patch(
            f"/api/books/{book_id}", headers=tw.H, json={"auto_publish": True}
        )
        assert while_running.status_code == 409
        assert tw.error_of(while_running)["code"] == "JOB_ACTIVE"
        assert app.state.worker._claim_next_job() == job_id
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            job = db.get(Job, job_id)
            assert row is not None and job is not None
            assert job.status == "running" and job.plan_approved is True
            assert job.plan_input_hash == new_hash
            assert row.plan_input_hash == new_hash and row.plan_approved is True
            assert row.status == "writing" and len(row.chapters) == 3


def test_delete_book_rejects_queued_publishing_and_uncertain_publications(
    tmp_path: Path,
) -> None:
    settings = tw.make_settings(tmp_path)
    app = build_disabled(settings)
    with TestClient(app) as client:
        tw.login(client, settings)
        tw.configure_mock_routes(client)
        book = tw.create_book(client, total_chapters=3, auto_publish=False)
        book_id = book["id"]
        seed_current_plan(app, book_id, 3)
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            chapter = db.scalar(
                select(Chapter).where(
                    Chapter.book_id == book_id, Chapter.chapter_number == 1
                )
            )
            assert row is not None and chapter is not None
            publication = build_publication(row, chapter)
            db.add(publication)
            db.commit()
            publication_id = publication.id

        cases = [
            ("queued", "PUBLICATION_ACTIVE"),
            ("publishing", "PUBLICATION_ACTIVE"),
            ("needs_attention", "PUBLICATION_NEEDS_ATTENTION"),
            ("published", "PUBLICATION_EXISTS"),
        ]
        for state, expected_code in cases:
            with app.state.session_factory() as db:
                publication = db.get(Publication, publication_id)
                assert publication is not None
                publication.status = state
                db.commit()
            response = client.delete(f"/api/books/{book_id}", headers=tw.H)
            assert response.status_code == 409, (state, response.text)
            assert tw.error_of(response)["code"] == expected_code
            with app.state.session_factory() as db:
                assert db.get(Book, book_id) is not None
                assert db.get(Publication, publication_id) is not None


def test_cancel_running_is_request_only_and_blocks_new_work(tmp_path: Path) -> None:
    settings = tw.make_settings(tmp_path)
    world = tw.FanqieWorld()
    llm = tw.GatedLLM(settings)
    app = build_disabled(settings, world, llm=llm)
    with TestClient(app) as client:
        tw.login(client, settings)
        tw.configure_mock_routes(client)
        book = tw.create_book(client, total_chapters=3, auto_publish=False)
        book_id = book["id"]
        plan_hash, _ = seed_current_plan(app, book_id, 3, chapter_status="pending")
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            assert row is not None
            job = Job(
                book_id=book_id,
                status="running",
                plan_approved=True,
                plan_input_hash=plan_hash,
                auto_publish=True,
                started_at=utcnow(),
            )
            db.add(job)
            db.flush()
            chapter1 = db.scalar(
                select(Chapter).where(
                    Chapter.book_id == book_id, Chapter.chapter_number == 1
                )
            )
            assert chapter1 is not None
            queued_before = build_publication(row, chapter1, job_id=job.id)
            db.add(queued_before)
            db.commit()
            job_id, first_pub_id = job.id, queued_before.id

        response = client.post(f"/api/jobs/{job_id}/cancel", headers=tw.H)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "running"
        assert body["cancel_requested"] is True
        assert body["finished_at"] is None
        with app.state.session_factory() as db:
            job = db.get(Job, job_id)
            assert job is not None and job.status == "running"
            first_pub = db.get(Publication, first_pub_id)
            assert first_pub is not None and first_pub.status == "cancelled"
            assert first_pub.error_code == "JOB_CANCELLED"
            # 即使取消后又留下一条排队发布，领取器也必须在远端操作前取消。
            chapter2 = db.scalar(
                select(Chapter).where(
                    Chapter.book_id == book_id, Chapter.chapter_number == 2
                )
            )
            row = db.get(Book, book_id)
            assert chapter2 is not None and row is not None
            leftover = build_publication(row, chapter2, job_id=job_id)
            db.add(leftover)
            db.commit()
            leftover_id = leftover.id

        worker = app.state.worker
        assert worker._claim_next_publication() is None
        with app.state.session_factory() as db:
            leftover = db.get(Publication, leftover_id)
            assert leftover is not None and leftover.status == "cancelled"
            assert leftover.error_code == "JOB_CANCELLED"
            assert leftover.attempts == 0

        # 已看到取消请求：不写新章、不调用模型，直接进入终态。
        state = asyncio.run(worker._process_chapter(job_id, 1))
        assert state == "cancelled"
        assert llm.kinds == []
        assert world.calls == []
        with app.state.session_factory() as db:
            job = db.get(Job, job_id)
            row = db.get(Book, book_id)
            assert job is not None and row is not None
            assert job.status == "cancelled" and job.cancel_requested is True
            assert job.finished_at is not None
            assert row.status == "cancelled"
            assert row.completed_at is None


def test_concurrent_job_creation_allows_only_one_active_job(tmp_path: Path) -> None:
    settings = tw.make_settings(tmp_path)
    app = build_disabled(settings)
    with TestClient(app) as client:
        tw.login(client, settings)
        tw.configure_mock_routes(client)
        book = tw.create_book(client, total_chapters=3, auto_publish=False)
        book_id = book["id"]
        workers = 8
        barrier = threading.Barrier(workers, timeout=10)

        def submit(_: int):
            barrier.wait()
            return client.post(f"/api/books/{book_id}/jobs", headers=tw.H)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            responses = [
                future.result(timeout=20)
                for future in [pool.submit(submit, index) for index in range(workers)]
            ]
        statuses = sorted(response.status_code for response in responses)
        assert statuses == [201] + [409] * (workers - 1), [
            (response.status_code, response.text[:160]) for response in responses
        ]
        for response in responses:
            if response.status_code == 409:
                assert tw.error_of(response)["code"] in ("JOB_ACTIVE", "JOB_CONFLICT")
        with app.state.session_factory() as db:
            rows = db.scalars(select(Job).where(Job.book_id == book_id)).all()
            assert len(rows) == 1 and rows[0].status == "queued"


def test_create_job_integrity_conflict_is_reported_as_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import books as books_router

    settings = tw.make_settings(tmp_path)
    app = build_disabled(settings)
    with TestClient(app) as client:
        tw.login(client, settings)
        tw.configure_mock_routes(client)
        book = tw.create_book(client, total_chapters=3, auto_publish=False)
        book_id = book["id"]
        # 模拟检查与插入之间仍被外部写入抢占：最终由数据库唯一索引兜底。
        monkeypatch.setattr(books_router, "_ensure_no_active_job", lambda db, book: None)
        first = client.post(f"/api/books/{book_id}/jobs", headers=tw.H)
        assert first.status_code == 201, first.text
        second = client.post(f"/api/books/{book_id}/jobs", headers=tw.H)
        assert second.status_code == 409, second.text
        assert tw.error_of(second)["code"] == "JOB_ACTIVE"
        with app.state.session_factory() as db:
            rows = db.scalars(select(Job).where(Job.book_id == book_id)).all()
            assert len(rows) == 1


def test_startup_cleans_legacy_duplicate_active_jobs_and_installs_unique_index(
    tmp_path: Path,
) -> None:
    settings = tw.make_settings(tmp_path)
    app = build_disabled(settings)
    with TestClient(app) as client:
        tw.login(client, settings)
        book = tw.create_book(client, total_chapters=2, auto_publish=False)
        book_id = book["id"]

    engine = app.state.engine
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX uq_jobs_active_book")
    with app.state.session_factory() as db:
        kept = Job(book_id=book_id, status="running", auto_publish=False)
        duplicate = Job(book_id=book_id, status="queued", auto_publish=False)
        db.add_all([kept, duplicate])
        db.commit()
        kept_id, duplicate_id = kept.id, duplicate.id

    # 旧库存在重复活动任务时，启动迁移必须清理重复项并留下可审计记录，而不是崩启动。
    init_db(engine)
    with app.state.session_factory() as db:
        kept_row = db.get(Job, kept_id)
        duplicate_row = db.get(Job, duplicate_id)
        assert kept_row is not None and duplicate_row is not None
        assert kept_row.status == "running"
        assert duplicate_row.status == "cancelled"
        assert duplicate_row.cancel_requested is True
        assert duplicate_row.error_code == "DUPLICATE_ACTIVE_JOB"
        assert f"#{kept_id}" in (duplicate_row.error_message or "")
        events = db.scalars(
            select(JobEvent).where(JobEvent.job_id == duplicate_id)
        ).all()
        assert any("多个活动任务" in event.message for event in events)

        blocked = Job(book_id=book_id, status="queued", auto_publish=False)
        db.add(blocked)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    index_names = {item["name"] for item in inspect(engine).get_indexes("jobs")}
    assert "uq_jobs_active_book" in index_names
    app.state.engine.dispose()


def test_remote_success_then_local_persist_failure_needs_reconciliation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = tw.make_settings(tmp_path)
    world = tw.FanqieWorld()
    app = build_disabled(settings, world)
    with TestClient(app) as client:
        tw.login(client, settings)
        tw.configure_fanqie(client)
        book = tw.create_book(
            client, title="落盘故障测试", total_chapters=1, auto_publish=False
        )
        book_id = book["id"]
        seed_current_plan(app, book_id, 1)
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            chapter = db.scalar(
                select(Chapter).where(Chapter.book_id == book_id)
            )
            assert row is not None and chapter is not None
            publication = build_publication(row, chapter)
            db.add(publication)
            db.commit()
            publication_id = publication.id

        worker = app.state.worker
        claimed = worker._claim_next_publication()
        assert claimed == publication_id
        original_persist = worker._persist_published

        def fail_after_remote_success(*args: Any, **kwargs: Any) -> bool:
            raise RuntimeError("simulated local database failure after remote success")

        monkeypatch.setattr(worker, "_persist_published", fail_after_remote_success)
        asyncio.run(worker._publish_one(publication_id))
        assert len(world.kind_calls("publish_article")) == 1
        with app.state.session_factory() as db:
            publication = db.get(Publication, publication_id)
            row = db.get(Book, book_id)
            assert publication is not None and row is not None
            assert publication.status == "needs_attention"
            assert publication.error_code == "PUBLISH_PERSIST_FAILED"
            assert publication.attempts == 1
            assert publication.fanqie_item_id == world.article_ids[0]
            assert row.fanqie_book_id == world.book_ids[0]
            receipts = db.scalars(
                select(PublicationReceipt).where(
                    PublicationReceipt.publication_id == publication_id
                )
            ).all()
            uncertain = [item for item in receipts if item.outcome == "needs_attention"]
            assert uncertain, [(item.stage, item.outcome) for item in receipts]
            assert uncertain[-1].remote_book_id == world.book_ids[0]
            assert uncertain[-1].remote_item_id == world.article_ids[0]

        # 未确认前禁止直接重试；确认后复用已保存的远端作品/章节，只重新提交发布。
        blocked = client.post(
            f"/api/publications/{publication_id}/retry", headers=tw.H
        )
        assert blocked.status_code == 409
        confirmed = client.post(
            f"/api/publications/{publication_id}/retry",
            headers=tw.H,
            json={"confirm_unknown": True},
        )
        assert confirmed.status_code == 200, confirmed.text
        monkeypatch.setattr(worker, "_persist_published", original_persist)
        assert worker._claim_next_publication() == publication_id
        asyncio.run(worker._publish_one(publication_id))
        with app.state.session_factory() as db:
            publication = db.get(Publication, publication_id)
            assert publication is not None
            assert publication.status == "published"
            assert publication.attempts == 2
            assert publication.error_code is None
        assert len(world.kind_calls("create_book")) == 1
        assert len(world.kind_calls("create_article")) == 1
        assert len(world.kind_calls("publish_article")) == 2


def test_publish_stops_and_keeps_receipt_if_publication_deleted_during_remote_call(
    tmp_path: Path,
) -> None:
    settings = tw.make_settings(tmp_path)
    world = tw.FanqieWorld()
    holder: dict[str, Any] = {}
    publication_ref: dict[str, int] = {}

    class DeleteAfterCreateBook(tw.StubFanqie):
        async def create_book(self, **kwargs: Any) -> str:
            remote_id = await super().create_book(**kwargs)
            with holder["factory"]() as db:
                publication = db.get(Publication, publication_ref["id"])
                assert publication is not None
                db.delete(publication)
                db.commit()
            return remote_id

    app = build_disabled(
        settings,
        world,
        fanqie_factory=lambda rules, credentials: DeleteAfterCreateBook(world),
    )
    with TestClient(app) as client:
        holder["factory"] = app.state.session_factory
        tw.login(client, settings)
        tw.configure_fanqie(client)
        book = tw.create_book(
            client, title="删除竞态测试", total_chapters=1, auto_publish=False
        )
        book_id = book["id"]
        seed_current_plan(app, book_id, 1)
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            assert row is not None and chapter is not None
            publication = build_publication(row, chapter)
            db.add(publication)
            db.commit()
            publication_ref["id"] = publication.id

        worker = app.state.worker
        pub_id = worker._claim_next_publication()
        assert pub_id == publication_ref["id"]
        asyncio.run(worker._publish_one(pub_id))
        # 本地发布记录在第一个远端副作用期间消失：不再创建章节或提交发布。
        assert len(world.kind_calls("create_book")) == 1
        assert world.kind_calls("create_article") == []
        assert world.kind_calls("publish_article") == []
        with app.state.session_factory() as db:
            assert db.get(Publication, pub_id) is None
            row = db.get(Book, book_id)
            assert row is not None and row.fanqie_book_id == world.book_ids[0]
            receipt = db.scalar(
                select(PublicationReceipt).where(
                    PublicationReceipt.publication_id == pub_id,
                    PublicationReceipt.stage == "create_book",
                    PublicationReceipt.outcome == "orphaned",
                )
            )
            assert receipt is not None
            assert receipt.remote_book_id == world.book_ids[0]
            assert receipt.book_id == book_id and receipt.chapter_number == 1


def test_publish_gate_cancels_before_any_remote_call_when_plan_is_invalid(
    tmp_path: Path,
) -> None:
    settings = tw.make_settings(tmp_path)
    world = tw.FanqieWorld()
    app = build_disabled(settings, world)
    with TestClient(app) as client:
        tw.login(client, settings)
        tw.configure_fanqie(client)
        book = tw.create_book(
            client, title="发布前设定失效", total_chapters=1, auto_publish=False
        )
        book_id = book["id"]
        seed_current_plan(app, book_id, 1)
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            chapter = db.scalar(select(Chapter).where(Chapter.book_id == book_id))
            assert row is not None and chapter is not None
            publication = build_publication(row, chapter)
            db.add(publication)
            db.commit()
            publication_id = publication.id

        worker = app.state.worker
        assert worker._claim_next_publication() == publication_id
        with app.state.session_factory() as db:
            row = db.get(Book, book_id)
            assert row is not None
            row.core_hook = "发布前被直接修改的关键设定"
            db.commit()
        asyncio.run(worker._publish_one(publication_id))
        assert world.calls == []
        with app.state.session_factory() as db:
            publication = db.get(Publication, publication_id)
            assert publication is not None
            assert publication.status == "cancelled"
            assert publication.error_code == "PUBLICATION_INVALIDATED"
            assert publication.attempts == 1
