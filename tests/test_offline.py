"""在项目根目录用 uv run --offline --with iphone-mcp python3 -B 本文件运行。

测试只复制测试所需的源文件到临时目录。所有设备、模型、OCR 和文件服务均为模拟对象。
测试按预期行为断言，失败表示该行为仍需修复。无需重启 Studio。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx


def setUpModule():
    global console, local_agent, os_bridge, skills
    source = Path.cwd() / "src"
    if not (source / "iphone_driver.py").is_file():
        raise RuntimeError("请在 iphone-agent 根目录运行")
    root = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(root.cleanup)
    isolated_src = Path(root.name) / "src"
    isolated_src.mkdir()
    for filename in ("iphone_driver.py", "commands.py", "live_agent.py", "agent_runtime.py", "console.py", "local_agent.py", "skills.py", "os_bridge.py"):
        shutil.copyfile(source / filename, isolated_src / filename)
    sys.path.insert(0, str(isolated_src))
    unittest.addModuleCleanup(sys.path.remove, str(isolated_src))
    import console, local_agent, os_bridge, skills


class OfflineChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for method in ("connect", "connect_ex"):
            guard = patch.object(socket.socket, method, side_effect=AssertionError("离线测试禁止联网"))
            guard.start()
            self.addCleanup(guard.stop)
        guard = patch("subprocess.Popen", side_effect=AssertionError("离线测试禁止启动进程"))
        guard.start()
        self.addCleanup(guard.stop)
        self.agent = local_agent.LocalAgentRunner(
            engine=AsyncMock(), config_path=self.root / "config.json", sessions_dir=self.root / "sessions"
        )
        self.agent.config.base_url = "https://first.invalid/v1"
        self.agent.config.model = "gpt-6.3-astra"
        self.agent._http = AsyncMock()
        self.agent._perceive = AsyncMock(return_value=("模拟画面", None, 1, []))
        self.engine = console.FastDeviceEngine()
        self.engine.fast_version = "test"
        self.engine.ensure_connected = AsyncMock()
        self.engine.device_locked = AsyncMock(return_value=False)
        self.engine._mirror_action = AsyncMock(return_value={"ok": True, "backend": "mirror"})
        self.addAsyncCleanup(self.agent.aclose)

    async def run_response(self, response):
        self.agent._http.post.return_value = response
        return await self.agent.run_blocking({
            "goal": "离线测试", "max_steps": 3, "step_delay_ms": 0, "vision": "off", "new_session": True
        })

    async def test_explicit_completion(self):
        content = json.dumps({"actions": [{"op": "done"}]})
        result = await self.run_response(httpx.Response(200, json={"choices": [{"message": {"content": content}}]}))
        self.assertEqual((result["state"], result["step"]), ("done", 1))

    async def test_failed_requests_are_not_completion(self):
        result = await self.run_response(httpx.Response(502, text=""))
        self.assertEqual(result["state"], "error", [event["error"] for event in result["events"]])

    async def test_step_limit_does_not_imply_success(self):
        self.agent.engine.dispatch.return_value = {"ok": True}
        content = json.dumps({"actions": [{"op": "sleep", "ms": 0}]})
        result = await self.run_response(httpx.Response(200, json={"choices": [{"message": {"content": content}}]}))
        self.assertNotEqual(result["state"], "done", "仅等待至步数上限，全程未给出完成信号")

    async def test_failed_navigation_prevents_tap(self):
        dispatch = self.agent.engine.dispatch
        dispatch.return_value = {"ok": False, "error": "打开失败"}
        await self.agent._execute_actions([
            {"op": "go", "spec": "模拟目标"}, {"op": "tap", "x": 10, "y": 20}
        ], "general")
        self.assertEqual([call.args[0]["action"] for call in dispatch.await_args_list], ["go"])

    async def test_failed_batch_cannot_finish_goal(self):
        self.agent.engine.dispatch.return_value = {"ok": False, "error": "模拟失败"}
        ok, done, *_ = await self.agent._execute_actions(
            [{"op": "tap", "x": 10, "y": 20}, {"op": "done"}], "general"
        )
        self.assertFalse(ok)
        self.assertFalse(done)

    async def test_no_second_batch_after_read_timeout(self):
        client = AsyncMock()
        client.request.side_effect = [
            httpx.ReadTimeout("已提交但响应超时"), httpx.Response(200, json={"value": {"ok": True}})
        ]
        self.engine.ensure_connected.return_value = client
        try:
            await self.engine.fast_json("POST", "/fast/batch", {"steps": [{"op": "tap", "x": 3, "y": 4}]})
        except (RuntimeError, httpx.HTTPError):
            pass
        self.assertEqual(client.request.await_count, 1)

    async def test_stop_during_model_discovery(self):
        self.agent.config.model = ""
        self.agent._run_loop = AsyncMock()
        entered, release = asyncio.Event(), asyncio.Event()

        async def probe(*args, **kwargs):
            entered.set()
            await release.wait()
            return {"ok": True, "selected_model": "gpt-6.3-astra"}

        with patch.object(local_agent, "test_sglang_connection", probe):
            start = asyncio.create_task(self.agent.start({"goal": "离线测试"}))
            await asyncio.wait_for(entered.wait(), 1)
            stop = asyncio.create_task(self.agent.stop())
            await asyncio.sleep(0)
            release.set()
            await asyncio.wait_for(asyncio.gather(start, stop, return_exceptions=True), 2)
            await asyncio.sleep(0)
        self.agent._run_loop.assert_not_awaited()

    async def test_session_change_during_compaction(self):
        a = self.agent
        for name in ("B", "A"):
            a.session_id = a.session_title = name
            a._messages = [{"role": "system", "content": "System-" + name}]
            for i in range(5):
                a._messages.extend({"role": role, "content": f"{name}-{i}"} for role in ("user", "assistant"))
            a.turns = 5
            a._persist_session()
        entered, release = asyncio.Event(), asyncio.Event()

        async def summarize(*args, **kwargs):
            entered.set()
            await release.wait()
            return httpx.Response(200, json={"choices": [{"message": {"content": "Summary-A"}}]})

        a._http.post = summarize
        task = asyncio.create_task(a.compact())
        await asyncio.wait_for(entered.wait(), 1)
        a.load_session("B")
        release.set()
        await asyncio.wait_for(task, 2)
        saved = json.loads((self.root / "sessions" / "B.json").read_text())
        self.assertEqual(saved["messages"][0]["content"], "System-B")

    async def test_endpoint_change_does_not_reuse_old_key(self):
        a = self.agent
        await a.update_config({"api_key": "dummy-only"})
        probe = AsyncMock(return_value={"ok": False})
        with patch.object(local_agent, "test_sglang_connection", probe):
            await a.update_config({"base_url": "https://second.invalid", "test": True})
        if probe.await_args:
            self.assertNotIn("dummy-only", probe.await_args.args)
            self.assertNotIn("dummy-only", probe.await_args.kwargs.values())

    async def test_landscape_path_matches_endpoint_swipe(self):
        self.engine.fast_json = AsyncMock(return_value={"ok": True})
        args = {"action": "swipe", "backend": "wda", "coord_space": "landscape", "orient": 8}
        await self.engine.dispatch(dict(args, x1=700, y1=100, x2=800, y2=200))
        endpoints = self.engine.fast_json.await_args.args[2]
        await self.engine.dispatch(dict(args, points=[[700, 100, 0], [800, 200, 300]]))
        points = self.engine.fast_json.await_args.args[2]["points"]
        self.assertEqual(points, [[endpoints["x1"], endpoints["y1"], 0], [endpoints["x2"], endpoints["y2"], 300]])

    async def test_mirror_batch_does_not_dispatch_to_wda(self):
        self.engine.fast_json = AsyncMock(return_value={"ok": True})
        await self.engine.dispatch({"action": "batch", "backend": "mirror", "steps": [{"op": "key", "button": "home"}]})
        self.engine.fast_json.assert_not_awaited()

    async def test_ocr_does_not_accept_previous_request(self):
        reader = asyncio.StreamReader()
        waiting = asyncio.Event()
        writer = Mock(drain=AsyncMock(side_effect=waiting.set))
        proc = SimpleNamespace(stdin=writer, stdout=reader)
        ocr = self.engine.ocr_daemon
        ocr._ensure_proc = AsyncMock(return_value=proc)
        first = asyncio.create_task(ocr.request({"path": "old"}))
        await asyncio.wait_for(waiting.wait(), 1)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        reader.feed_data(b'{"ok":true,"id":1,"text":"old"}\n{"ok":true,"id":2,"text":"new"}\n')
        result = await ocr.request({"path": "new"}, timeout=.5)
        self.assertNotEqual(result.get("text"), "old")

    async def test_stream_subscriber_released_or_notified(self):
        q = await self.engine.subscribe_stream()
        try:
            await self.engine._close_links()
            self.assertTrue(q not in self.engine._stream_subscribers or not q.empty() or self.engine._stream_task is not None,
                            "推流任务已取消，但队列没有结束通知且仍在订阅列表中")
        finally:
            await self.engine.unsubscribe_stream(q)

    def test_start_anchor_blocks_unexpected_screen(self):
        act = Mock(return_value={"ok": True})
        runner = skills.SkillRunner(act, observer=lambda mode: "页面 B")
        runner.run({"name": "test", "anchors": {"start_expect": ["页面 A"]},
                    "steps": [{"op": "tap", "x": 10, "y": 10}]})
        act.assert_not_called()

    def test_wait_gone_when_still_visible(self):
        runner = skills.SkillRunner(lambda _: {"ok": True}, observer=lambda mode: "加载中")
        result = runner.run({"name": "test", "steps": [{"op": "wait", "text": "加载中", "gone": True, "timeout": 0}]})
        self.assertFalse(result["ok"])

    def test_compiled_wait_gone_does_not_require_text(self):
        event = {"action": "wait", "params": {"text": "加载中", "gone": True}, "ok": True}
        skill = skills.compile_trace([event], "test", "模拟等待", save=False)
        self.assertNotIn("加载中", skill.get("anchors", {}).get("end_expect", []))

    async def test_incomplete_transfer_preserves_file(self):
        class PartialFile:
            def __init__(self, *args):
                self.data = iter([b"abc", b""])

            def stat(self, *args):
                return {"st_size": 8}

            def fopen(self, *args):
                return 1

            def fread(self, *args):
                return next(self.data, b"")

            def fclose(self, *args):
                pass

        dst = self.root / "test.bin"
        dst.write_bytes(b"original")
        mods = {"create_using_usbmux": lambda: object(), "AfcService": PartialFile}
        with patch.object(os_bridge, "_import_pmd3", return_value=(mods, None)):
            result = await os_bridge.async_pull_file("/DCIM/test.bin", str(dst))
        self.assertEqual((result.get("ok"), dst.read_bytes()), (False, b"original"))


    @staticmethod
    def screen(*texts, bundle="test.app"):
        return {"ok": True, "screen": [420, 912], "app": {"bundleId": bundle},
                "elements": [dict(x=50, y=i*45+60, t="Button", l=t, e=True)
                             for i, t in enumerate(texts)]}

    async def turn(self, *steps, **kw):
        return await self.engine.dispatch(dict(action="step", steps=list(steps), backend="wda", **kw))

    async def test_guarded_reference_matches_fresh_page(self):
        phone = self.engine
        phone.fast_json = AsyncMock(side_effect=[
            self.screen("标题", "下一步"), self.screen("标题", "下一步"),
            {"ok": True}, self.screen("已到达")])
        seen = await phone.dispatch(dict(action="see", query="下一步", backend="wda"))
        ref = seen["items"][0]["ref"]
        response = await self.turn(dict(op="tap", ref=ref), if_view=seen["view"], expect="已到达")
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["observation"]["items"][0]["text"], "已到达")
        requests = phone.fast_json.await_args_list
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[2].args[2]["y"], 105)

    async def test_old_ref_stops_before_touch(self):
        phone = self.engine
        phone.fast_json = AsyncMock(side_effect=[
            self.screen("按钮"), self.screen("按钮", bundle="other.app")])
        seen = await phone.dispatch(dict(action="see", backend="wda"))
        result = await self.turn(dict(op="tap", ref=seen["items"][0]["ref"]))
        self.assertEqual(result["code"], "stale_view")
        self.assertTrue(all(c.args[0] == "GET" for c in phone.fast_json.await_args_list))

    async def test_duplicate_label_has_no_click(self):
        self.engine.fast_json = AsyncMock(return_value=self.screen("更多", "更多"))
        result = await self.turn(dict(op="tap", text="更多"), dict(op="type", text="x"))
        self.assertEqual(result["code"], "target_ambiguous")
        self.engine.fast_json.assert_awaited_once()

    async def test_all_steps_preflight(self):
        self.engine.fast_json = AsyncMock()
        for invalid in [dict(op="tap", x=-1, y=2), dict(op="go", typo=True),
                        dict(op="type", text="x", submit="false"), dict(op="unknown")]:
            r = await self.turn(dict(op="key", button="home"), invalid)
            self.assertEqual(r["code"], "invalid_plan")
        self.engine.fast_json.assert_not_awaited()

    async def test_timeout_returns_observation_and_prevents_writes(self):
        self.engine.fast_json = AsyncMock(return_value=self.screen("加载中"))
        r = await self.turn(dict(op="wait", text="加载中", gone=True, timeout=0),
                            dict(op="tap", x=40, y=40))
        self.assertEqual(r["code"], "expect_timeout")
        self.assertEqual(r["observation"]["count"], 1)
        self.engine.fast_json.assert_awaited_once()

    async def test_observation_reused_after_verification(self):
        self.engine.fast_json = AsyncMock(side_effect=[
            {"ok": True}, self.screen("页面", bundle="demo.app")])
        r = await self.turn(dict(op="open", app="demo.app"))
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["results"][0]["verified"])
        self.assertEqual(self.engine.fast_json.await_count, 2)

    async def test_image_mode_never_requires_tree(self):
        self.engine.fast_json = AsyncMock(return_value={"ok": True})
        self.engine.capture_screen_bytes = AsyncMock(return_value=(b"abc", {}))
        r = await self.turn(dict(op="scroll", direction="down"), output="image")
        self.assertEqual(r.get("image"), "YWJj")
        self.engine.fast_json.assert_awaited_once()
        self.assertFalse(self.engine.capture_screen_bytes.await_args.kwargs["allow_cache"])

    async def test_unknown_write_fences_all_later_actions(self):
        self.engine.fast_json = AsyncMock(return_value={"ok": False, "uncertain": True})
        r = await self.turn(dict(op="tap", x=2, y=3), dict(op="type", text="x"))
        self.assertTrue(r.get("uncertain"))
        self.engine.fast_json.assert_awaited_once()

    async def test_single_owner_and_halt(self):
        e = self.engine
        e.fast_json = AsyncMock()
        t = asyncio.create_task(self.turn(dict(op="sleep", ms=9000), dict(op="tap", x=1, y=2)))
        await asyncio.sleep(0)
        for command in ("tap", "agent_start", "skill_run", "step"):
            busy = await e.dispatch(dict(action=command, x=2, y=3))
            self.assertEqual(busy["code"], "busy")
        self.assertEqual(e.progress()["phase"], "sleep")
        await e.dispatch(dict(action="halt"))
        r = await asyncio.wait_for(t, 0.5)
        self.assertEqual(r["code"], "stopped")
        self.assertFalse(e.progress())
        e.fast_json.assert_not_awaited()

    async def test_halt_interrupts_worker_thread(self):
        e = self.engine
        e.fast_json = AsyncMock(return_value={"ok": True})
        skill = {"name": "halt", "steps": [{"op": "sleep", "ms": 5000}, {"op": "key", "button": "home"}]}
        task = asyncio.create_task(e.dispatch(dict(action="skill_run", skill=skill, backend="wda")))
        await asyncio.sleep(0)
        await e.halt()
        result = await asyncio.wait_for(task, 1)
        self.assertFalse(result["ok"])
        self.assertFalse(e.progress())
        e.fast_json.assert_not_awaited()

    async def test_worker_dispatch_inherits_ownership(self):
        e = self.engine
        e.fast_json = AsyncMock(return_value={"ok": True})
        skill = {"name": "key", "steps": [{"op": "key", "button": "home"}]}
        result = await e.dispatch(dict(action="skill_run", skill=skill, backend="wda"))
        self.assertTrue(result["ok"], result)
        e.fast_json.assert_awaited_once()

    async def test_untrusted_or_invalid_model_output_is_not_executed(self):
        for raw in ('<think>{"op":"tap","x":1,"y":2}',
                    '{"actions":[null,{"op":"tap","x":1,"y":2}]}'):
            with self.assertRaises(ValueError):
                local_agent.parse_llm_decision(raw)

    async def test_agent_does_not_retry_dispatch_type_error(self):
        self.agent.engine.dispatch.side_effect = TypeError("after writing")
        with self.assertRaises(TypeError):
            await self.agent._dispatch_engine({"action": "key", "button": "home"})
        self.agent.engine.dispatch.assert_awaited_once()

    async def test_agent_steer_and_cancel(self):
        a = self.agent
        first, second = asyncio.Event(), asyncio.Event()
        calls = []

        async def decide(**kw):
            calls.append(kw["obs_text"])
            (second if len(calls) > 1 else first).set()
            await asyncio.Event().wait()

        a._call_llm = decide
        initial = await a.start({"goal": "old", "new_session": True})
        await asyncio.wait_for(first.wait(), 1)
        replacement = await a.steer("new")
        self.assertEqual(initial["session_id"], replacement["session_id"])
        await asyncio.wait_for(second.wait(), 1)
        await a.stop()
        self.assertIn("new", calls[1])
        self.assertEqual(a.state, "stopped")
        a.engine.dispatch.assert_not_awaited()

    async def test_agent_reuses_observation_and_checks_done(self):
        a = self.agent
        del a._perceive
        first = dict(ok=True, app="demo", items=[dict(ref="abc.1",role="Button",x=10,y=20,text="OK")],
                     view="abc")
        second = dict(first, view="def")
        a.engine.dispatch.side_effect = [first, {"ok": True, "observation": second}]
        decisions = [{"actions": [{"op": "tap", "ref": "abc.1"}, {"op": "done"}]},
                     {"actions": [{"op": "done"}]}]
        a._http.post.side_effect = [httpx.Response(200, json={"choices": [{"message": {
            "content": json.dumps(d)}}]}) for d in decisions]
        res = await a.run_blocking({"goal":"test", "max_steps":2, "step_delay_ms":0, "vision":"off"})
        self.assertEqual((res["ok"],res["step"]), (True,2), res["last_error"])
        self.assertEqual([call.args[0]["action"] for call in a.engine.dispatch.await_args_list], ["see","step"])
        self.assertIn("view=def", a._messages[-2]["content"])

    def test_postcondition_mismatch_never_repeats_tap(self):
        act = Mock(return_value={"ok": True})
        runner = skills.SkillRunner(act, observer=lambda mode: "页面 B")
        r = runner.run({"name":"test", "steps":[{"op":"tap","x":1,"y":1,"expect":["A"],"retries":2}]})
        self.assertFalse(r["ok"])
        act.assert_called_once()

    def test_gone_wait_not_deduplicated_with_appear(self):
        events = [{"action":"wait", "params":{"text":"加载中", "gone":gone}, "ok":True}
                  for gone in (False,True)]
        skill = skills.compile_trace(events, "test", "模拟等待", save=False)
        self.assertEqual(len(skill["steps"]), 2)
        self.assertNotIn("加载中", skill.get("anchors", {}).get("end_expect", []))


    async def test_locked_phone_rejects_reads_and_writes(self):
        e = self.engine
        e.device_locked.return_value = True
        e.fast_json = AsyncMock()
        e.fast_screen_bytes = AsyncMock()
        for args in [dict(action="see"), dict(action="frame"),
                     dict(action="step", steps=[dict(op="open", app="计算器")])]:
            r = await e.dispatch(dict(args, backend="wda"))
            self.assertEqual(r.get("code"), "locked")
            self.assertNotIn("items", r)
        e.fast_json.assert_not_awaited()
        e.fast_screen_bytes.assert_not_awaited()

    async def test_command_is_local_and_preflights_all_clauses(self):
        e = self.engine
        e.fast_json = AsyncMock()
        for text in ["打开计算器，然后没有这条指令", "打开计算器，然后打开不存在的应用"]:
            r = await e.dispatch(dict(action="command", text=text, backend="wda"))
            self.assertFalse(r["ok"], r)
        r = await e.dispatch(dict(action="command", text="打开计算器，然后回到桌面", dry_run=True))
        self.assertEqual([s["op"] for s in r["plan"]["steps"]], ["open", "key"])
        e.fast_json.assert_not_awaited()

    async def test_compound_command_verifies_both_transitions(self):
        e = self.engine
        e.fast_json = AsyncMock(side_effect=[
            {"ok": True}, self.screen("1", bundle="com.apple.calculator"),
            {"ok": True}, self.screen("桌面", bundle="com.apple.springboard")])
        r = await e.dispatch(dict(action="command", text="打开计算器，然后回到桌面", backend="wda"))
        self.assertTrue(r["ok"], r)
        self.assertEqual([s.get("verified") for s in r["results"]], [True, True])

    async def test_secure_field_value_excluded_and_since_unchanged(self):
        e = self.engine
        raw = self.screen("密码")
        raw["elements"][0].update(t="SecureTextField", v="secret-placeholder")
        e.fast_json = AsyncMock(return_value=raw)
        v = await e.dispatch(dict(action="see", backend="wda"))
        self.assertNotIn("secret-placeholder", json.dumps(v))
        same = await e.dispatch(dict(action="see", backend="wda", since=v["view"]))
        self.assertTrue(same["unchanged"])
        self.assertFalse(same["items"])

    async def test_get_can_reconnect(self):
        first = AsyncMock()
        second = AsyncMock()
        first.request.side_effect = httpx.ReadTimeout("connection interrupted")
        second.request.return_value = httpx.Response(200, json={"value": {"ok": True}})
        self.engine.ensure_connected.side_effect = [first, second]
        result = await self.engine.fast_json("GET", "/fast/ping")
        self.assertTrue(result["ok"])
        self.engine.ensure_connected.assert_awaited_with(force_reconnect=True)

    async def test_stop_overrides_concurrent_steer(self):
        a = self.agent
        writing, release = asyncio.Event(), asyncio.Event()
        async def blocked(*args, **kw):
            writing.set()
            await release.wait()
            return {"ok": True}
        a.engine.dispatch = blocked
        a._http.post.return_value = httpx.Response(200, json={"choices": [{"message": {
            "content": '{"actions":[{"op":"tap","x":20,"y":30}]}'}}]})
        await a.start({"goal":"first", "new_session":True})
        await asyncio.wait_for(writing.wait(), 1)
        change = asyncio.create_task(a.steer("replacement"))
        await asyncio.sleep(0)
        stop = asyncio.create_task(a.stop())
        await asyncio.sleep(0)
        release.set()
        r, _ = await asyncio.wait_for(asyncio.gather(change, stop), 1)
        self.assertFalse(r["ok"])
        self.assertFalse(a.running)
        self.assertEqual(a.state, "stopped")

    async def test_credential_change_is_atomic_and_private(self):
        a = self.agent
        await a.update_config({"api_key": "dummy-only"})
        self.assertEqual(a.config_path.stat().st_mode & 0o777, 0o600)
        with patch.object(local_agent, "test_sglang_connection", AsyncMock(return_value={"ok":False})):
            res = await a.update_config({"base_url":"https://other.invalid", "test":True})
        self.assertFalse(res["ok"])
        self.assertNotIn("dummy-only", json.dumps(res))
        self.assertEqual(a.config.key_for("https://other.invalid"), "")
        self.assertEqual(a.config.key_for("https://first.invalid"), "dummy-only")
        await a.update_config({"base_url":"https://other.invalid"})
        self.assertFalse(a.config.api_key)


    async def test_animation_settles_before_first_touch(self):
        import io
        import time
        from PIL import Image

        def jpeg(level):
            buf = io.BytesIO()
            Image.new("L", (90, 160), level).save(buf, format="JPEG")
            return buf.getvalue(), {}

        e = self.engine
        e.turns.last_navigation = time.monotonic() - 0.45
        e.fast_screen_bytes = AsyncMock(side_effect=[jpeg(0), jpeg(180), jpeg(180)])
        e.fast_json = AsyncMock(side_effect=[
            self.screen("更改模式"), {"ok": True}, self.screen("科学")])
        r = await self.turn(dict(op="tap", text="更改模式", expect="科学"))
        self.assertTrue(r["ok"], r)
        self.assertEqual(e.fast_screen_bytes.await_count, 3)
        self.assertEqual(sum(c.args[0]=="POST" for c in e.fast_json.await_args_list), 1)

    async def test_halt_while_waiting_for_animation(self):
        import time
        e = self.engine
        e.turns.last_navigation = time.monotonic()
        e.fast_json = AsyncMock()
        e.fast_screen_bytes = AsyncMock(side_effect=RuntimeError("unexpected frame read"))
        started = asyncio.Event()

        async def pause(op):
            started.set()
            await op.sleep(8)
            return True
        e.turns.settle = pause
        pending = asyncio.create_task(self.turn(dict(op="tap", text="按钮")))
        await asyncio.wait_for(started.wait(), 1)
        await e.halt()
        r = await asyncio.wait_for(pending, .5)
        self.assertEqual(r["code"], "stopped")
        e.fast_json.assert_not_awaited()



    def live_page(self, app, *labels):
        return console.agent_runtime.compact_screen(self.screen(*labels, bundle=app))

    def test_live_filters_private_labels_and_values(self):
        live = console.live_agent
        home = self.live_page(live.HOME, "私人应用", "通知")
        home_page, ids, image = live.context_for(home, None, True)
        self.assertEqual((home_page, ids, image), (dict(app="主屏幕", labels=[], controls=[]), {}, None))
        view = self.live_page(live.SETTINGS, "账号信息", "日期与时间", "24小时制", "时区")
        view["items"][1]["value"] = "不应公开的值"
        data, targets, jpeg = live.context_for(view, None, True)
        self.assertNotIn("账号", str(data))
        self.assertNotIn("不应公开", str(data))
        self.assertEqual([t["text"] for t in targets.values()], ["日期与时间"])
        self.assertIsNone(jpeg)
        for invalid in (dict(view, app="unknown.example"), dict(view, alert=True)):
            with self.assertRaises(RuntimeError):
                live.context_for(invalid, None, True)

    def test_live_crops_only_recognized_portrait_keypad(self):
        import io
        from PIL import Image
        live = console.live_agent
        view = self.live_page(live.CALC, "更改模式", "旧结果")
        view["items"].extend(dict(text=str(n), role="Key", y=600) for n in range(8))
        source = Image.new("RGB", (200, 420), "black")
        source.paste("red", (0, 0, 200, 235))
        buf = io.BytesIO()
        source.save(buf, "JPEG")
        frame = live.Frame(0, 1, buf.getvalue(), None)
        page, _, jpeg = live.context_for(view, frame, True)
        self.assertNotIn("旧结果", str(page))
        with Image.open(io.BytesIO(jpeg)) as crop:
            self.assertEqual(crop.size, (200, 141))
            self.assertEqual(crop.convert("L").getextrema(), (0, 0))
        view["items"].pop()
        self.assertIsNone(live.context_for(view, frame, True)[2])

    def test_live_filtered_actions_have_no_free_tap_or_typing(self):
        live = console.live_agent
        view = self.live_page(live.SETTINGS, "通用", "24小时制")
        page, targets, _ = live.context_for(view, None, True)
        self.assertEqual(live.to_step(dict(op="tap", id=1), targets, page, view, True)["ref"],
                         view["items"][0]["ref"])
        for decision in (dict(op="tap", id=2), dict(op="tap", id=True), dict(op="tap", x=0, y=0),
                         dict(op="open", app="相册"), dict(op="type", text="abc"), dict(op="dismiss")):
            with self.assertRaises(ValueError):
                live.to_step(decision, targets, page, view, True)

    def test_live_checkpoints_are_ordered_and_ignore_negation(self):
        checks = console.live_agent.Checkpoints("不要打开设置，打开时钟，切到秒表，回到桌面")
        checks.observe({"app":"主屏幕"})
        self.assertEqual(checks.required, ["时钟", "秒表", "主屏幕"])
        checks.observe({"app":"时钟", "section":"秒表"})
        self.assertEqual(checks.required, ["主屏幕"])
        checks.observe({"app":"主屏幕"})
        self.assertEqual(checks.required, [])
        checks.observe({"app":"计算器"})
        self.assertEqual(checks.required, ["主屏幕"])

    def test_live_factual_summary_and_targeted_reading(self):
        live = self.engine.live
        live.goal = "打开计算器，查看底色。打开时钟，最后报告底色"
        self.assertTrue(live.needs_reading({"app":"计算器"}, b"pixels"))
        self.assertFalse(live.needs_reading({"app":"时钟"}, b"pixels"))
        live.events.append({"note":"看到了科学"})
        live.events.append({"note":"看到了秒表"})
        self.assertEqual(live.final_answer("菜单里有"), "看到了科学。看到了秒表")
        self.assertEqual(live.final_answer("完整回答"), "完整回答")

    async def test_live_schema_and_output_must_obey_task(self):
        live = self.engine.live
        live.goal = "打开时钟"
        live.checks = console.live_agent.Checkpoints(live.goal)
        cfg = SimpleNamespace(model="Qwen4-35B-A3B", base_url="https://unused.invalid", api_key="")
        client = AsyncMock()
        def response(op, model=cfg.model):
            return httpx.Response(200, json=dict(model=model, choices=[
                dict(message=dict(content=json.dumps(dict(op=op))))]))
        page = dict(app="计算器", controls=[[1, "更改模式"]], labels=[])
        client.post.return_value = response("done")
        with self.assertRaises(ValueError):
            await live.decide(client, cfg, page, None, [{"action":"wait"}])
        body = client.post.await_args.kwargs["json"]
        schema = body["response_format"]["json_schema"]["schema"]
        self.assertEqual(body["model"], cfg.model)
        self.assertFalse(set(schema["properties"]["op"]["enum"]) & {"wait", "tap", "done", "type"})
        client.post.return_value = response("wait", "mismatch")
        with self.assertRaisesRegex(RuntimeError, "模型不符"):
            await live.decide(client, cfg, page, None, [])
        self.assertFalse((await live.start(dict(goal="不可用的服务")))["ok"])



    def mock_live(self):
        live = console.live_agent
        e = self.engine
        e.local_agent.config.base_url = "https://unused.invalid"
        e.local_agent.config.model = "Qwen4-35B-A3B"
        e.turns.read = AsyncMock(return_value=self.live_page(live.HOME))
        e.dispatch = AsyncMock(return_value={"ok": True})

        async def frame(eyes, after):
            eyes.frames += 1
            eyes.latest = live.Frame(after, eyes.frames, b"", live.Image.new("L", (48, 84)))
            return eyes.latest

        async def idle(eyes):
            await asyncio.Event().wait()

        for method, impl in (("fresh", frame), ("collect", idle)):
            mock = patch.object(live.Eyes, method, impl)
            mock.start()
            self.addCleanup(mock.stop)
        self.addAsyncCleanup(e.live.stop)
        return e.live

    async def test_live_replace_cancels_model_and_fences_late_writes(self):
        agent = self.mock_live()
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def decide(*args):
            agent.calls += 1
            if agent.goal == "旧任务":
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    return dict(op="open", app="计算器")
            return dict(op="done", answer="新任务已完成")

        agent.decide = decide
        original = await agent.start(dict(goal="旧任务"))
        await asyncio.wait_for(entered.wait(), 1)
        fresh = await agent.start(dict(goal="新任务", if_generation=original["generation"]))
        self.assertTrue(fresh["ok"])
        await asyncio.wait_for(agent.task, 1)
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(agent.eyes.latest)
        self.assertEqual(agent.answer, "新任务已完成")
        await agent.stop()
        self.assertFalse((await agent.start(dict(goal="迟到的请求", if_generation=fresh["generation"])))["ok"])
        self.engine.dispatch.assert_not_awaited()

    async def test_live_stale_frame_cannot_move_phone(self):
        agent = self.mock_live()

        async def decide(*args):
            agent.calls += 1
            frame = agent.eyes.latest
            agent.eyes.latest = console.live_agent.Frame(frame.ts, 2, b"", console.live_agent.Image.new("L", (48,84), 120))
            return dict(op="open", app="计算器")

        agent.decide = decide
        await agent.start(dict(goal="打开计算器", max_steps=1))
        await asyncio.wait_for(agent.task, 1)
        self.assertEqual((agent.state, agent.dropped, agent.steps), ("limit", 1, 0))
        self.engine.dispatch.assert_not_awaited()

    async def test_live_unexpected_app_stops_before_second_decision(self):
        agent = self.mock_live()
        agent.decide = AsyncMock(return_value=dict(op="open", app="时钟"))
        await agent.start(dict(goal="打开时钟，切到秒表"))
        await asyncio.wait_for(agent.task, 1)
        self.assertIn("前台应用意外切换", agent.error)
        self.assertEqual(agent.state, "error")
        agent.decide.assert_awaited_once()
        self.engine.dispatch.assert_awaited_once()
        self.assertEqual(self.engine.dispatch.await_args.args[0]["if_view"], self.engine.turns.read.return_value["view"])

    def test_live_read_only_mode_does_not_offer_menu_tap(self):
        agent = self.engine.live
        page = {"app":"计算器", "controls":[[1, "更改模式"]]}
        agent.goal = "打开计算器，确认看到更改模式"
        self.assertNotIn("tap", agent.permitted(page, []))
        agent.goal = "打开计算器，点击更改模式"
        self.assertIn("tap", agent.permitted(page, []))



    async def test_live_tab_must_be_seen_before_leaving_clock(self):
        agent = self.mock_live()
        live = console.live_agent
        clock = self.live_page(live.CLOCK, "秒表", "闹钟")
        for item in clock["items"]:
            item["y"] = 850
        before = dict(clock, items=clock["items"] + [
            dict(text="闹钟", role="NavigationBar", y=65, x=210)])
        after = dict(clock, items=clock["items"] + [
            dict(text="秒表", role="NavigationBar", y=65, x=210)])
        self.engine.turns.read.side_effect = [before, before, after, self.live_page(live.HOME)]
        calls = []
        async def decide(client, cfg, page, *args):
            agent.calls += 1
            calls.append(page.get("section", page["app"]))
            return [dict(op="tap", id=1), dict(op="home"), dict(op="done")][agent.calls-1]
        agent.decide = decide
        await agent.start(dict(goal="切到秒表，回到主屏幕"))
        await asyncio.wait_for(agent.task, 1)
        self.assertEqual(agent.state, "done", agent.error)
        self.assertEqual(calls, ["闹钟", "秒表", "主屏幕"])
        self.assertEqual(self.engine.dispatch.await_count, 2)
        self.assertEqual(agent.checks.required, [])

    async def test_live_stop_interrupts_unfinished_step(self):
        agent = self.mock_live()
        started = asyncio.Event()
        operation = console.agent_runtime.Operation("step")
        async def execute(*args, **kwargs):
            self.engine.operation = operation
            started.set()
            await operation.wake.wait()
            self.engine.operation = None
            return {"ok": False, "code":"stopped"}
        self.engine.dispatch.side_effect = execute
        agent.decide = AsyncMock(return_value=dict(op="open", app="时钟"))
        await agent.start(dict(goal="打开时钟"))
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.wait_for(agent.stop(), 1)
        self.assertTrue(operation.cancelled.is_set())
        self.assertEqual((agent.state, agent.steps, agent.running), ("stopped", 0, False))
        self.engine.dispatch.assert_awaited_once()


    def test_live_next_section_constrains_exits_and_detects_cycles(self):
        agent = self.engine.live
        agent.checks = console.live_agent.Checkpoints("打开设置，进入通用，再进入日期与时间，打开计算器")
        page = {"app":"设置", "section":"日期与时间", "controls":[[1, "通用", "返回上一层"]]}
        agent.checks.observe(page)
        self.assertEqual(agent.required_section(page), "通用")
        self.assertEqual(set(agent.permitted(page, [])) & {"open", "home", "tap"}, {"tap"})
        agent.checks.observe(dict(page, section="通用"))
        agent.checks.observe(page)
        self.assertIn("open", agent.permitted(page, []))
        repeat = console.live_agent.repeats_cycle
        a, b = ("计算器", "home", 0), ("主屏幕", "open", 0)
        self.assertTrue(repeat([a,b,a], b))
        self.assertFalse(repeat([a,b,a], ("主屏幕", "open", 1)))
        self.assertFalse(repeat([a,b], a))


if __name__ == "__main__":
    unittest.main(verbosity=2)

