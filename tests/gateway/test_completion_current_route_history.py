import pytest

from gateway.config import GatewayConfig, Platform
from gateway.run import GatewayRunner, _profile_runtime_scope
from gateway.session import SessionSource
from tests.fixtures.storage_seed import seed_session


@pytest.mark.asyncio
async def test_completion_from_a_former_workers_old_parent_keeps_the_adopted_route(tmp_path, request):
    with _profile_runtime_scope(tmp_path):
        runner = GatewayRunner(GatewayConfig(sessions_dir=tmp_path / "sessions"))
        request.addfinalizer(runner.close_all_session_db_handles)
        request.addfinalizer(runner.session_store.close_all_db_handles)
        store = runner.session_store
        current = store.get_or_create_session(SessionSource(
            platform=Platform.TELEGRAM, chat_id="adopting-chat", chat_type="dm",
        ))
        parent = store.get_or_create_session(SessionSource(
            platform=Platform.TELEGRAM, chat_id="original-owner", chat_type="dm",
        ))
        worker = seed_session(store.persistence, "worker", "subagent",
                              parent_session_id=parent.session_id,
                              model_config={"_delegate_from": parent.session_id})
        route = store.switch_session(current.session_key, worker, expected_session_id=current.session_id)
        assert route is not None
        row = store.persistence.sessions.get(worker)
        assert row.model_config["_chat_adopted"]
        assert store.persistence.sessions.get(parent.session_id).ended_at is None

        descendant = seed_session(store.persistence, "descendant", "subagent",
                                  model_config={"_delegate_from": worker})
        assert await runner._classify_completion_owner(descendant, route.session_key) == (
            "deliver", worker, worker,
        )
        proof = await runner._classify_completion_owner(parent.session_id, route.session_key)
        resolved = await runner._resolve_async_delegation_session(route, parent.session_id)
        assert (proof[0], resolved) == ("terminal", None)
        assert store.peek_session_id(route.session_key) == worker
