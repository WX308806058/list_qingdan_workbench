"""抽取规则的回归测试：群聊什么才算「我的事」、待回怎么判。

    python tests/test_rules.py

全程使用临时目录，不读写任何真实数据。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))
import pipeline  # noqa: E402

BASE = 1795000000
TMP = tempfile.mkdtemp(prefix="wb-rule-")

STATE_FILES = (("RECORDS", "records.json"), ("PROJ_STATUS", "projects_status.json"),
               ("REMOVED", "projects_removed.json"), ("IGNORED", "ignored.json"),
               ("MANUAL_MAP", "manual_map.json"))


def _put(name, obj):
    path = os.path.join(TMP, name)
    pipeline.write_json(path, obj)
    return path


def reset():
    """把所有状态文件指到同一个临时目录并清空。

    路径必须稳定：ignore_chat 之类写的是 pipeline.IGNORED 当前指向的文件，
    每次换目录会把上一步写下的状态丢掉。
    """
    pipeline.PROJECTS = _put("projects.json", {"config": {}, "projects": [
        {"id": "grp", "name": "群项目", "match": ["*测试群*"], "open": []},
        {"id": "priv", "name": "私聊项目", "match": ["*私聊*"], "open": []},
    ]})
    for attr, name in STATE_FILES:
        setattr(pipeline, attr, _put(name, {}))
    pipeline.STATE = os.path.join(TMP, "state.json")


def msg(t, who, text):
    return {"ts": BASE + t * 60, "who": who, "text": text}


def chat(uname, name, items):
    return {"username": uname, "name": name, "lastActive": items[-1]["ts"],
            "messages": len(items), "newMessages": 0, "items": items,
            "auto": [{"text": i["text"], "who": i["who"], "ts": i["ts"]} for i in items]}


def build(chats, fresh=True):
    """跑一遍 build_state，返回 {文本: (who, 待回)}（测试里文本互不相同）。

    fresh=False 保留上一步写下的状态文件（例如刚忽略的会话表）。
    """
    if fresh:
        reset()
    state = pipeline.build_state({"at": BASE + 3600, "selfNames": ["小王"], "chats": chats,
                                  "windowDays": 14, "warnings": []})
    return {r["text"]: (r["who"], r["pendingReply"])
            for proj in state["projects"] for r in proj["records"]}


RESULTS = []
FAILS = []


def check(name, cond, detail=""):
    RESULTS.append(name)
    if not cond:
        FAILS.append(f"{name} {detail}")
        print(f"  ✗ {name} {detail}")
    else:
        print(f"  ✓ {name}")


def test_group():
    print("[群聊] 只认 @我、或紧邻前后一句有我发言的")
    items = [
        msg(1, "甲", "@小王 麻烦帮忙看一下这个接口问题"),   # @我，我 t2 回了
        msg(2, "我", "好的我下午看"),
        msg(3, "乙", "那就麻烦今天改一下吧"),               # 紧跟我的发言
        msg(4, "我", "已经改好了"),
        msg(5, "乙", "顺便把报价单也发我一下"),             # 紧跟我的发言
        msg(6, "甲", "另外那个报表也要调整一下格式"),       # 甲乙之间
        msg(7, "乙", "这个报表我来处理"),                   # 甲乙之间
        msg(8, "戊", "@小王 上次那个问题还在吗"),           # @我，我 t9 回了
        msg(9, "我", "已经解决了"),
        msg(10, "甲", "日志那边也一并看看"),                # 紧跟我的发言
        msg(11, "己", "@小王 明天把接口文档发我一下"),       # @我，我没回
    ]
    got = build([chat("x@chatroom", "测试群", items)])
    text = {i["ts"]: i["text"] for i in items}

    for keep in (1, 3, 5, 8, 10, 11):
        check(f"群聊 t={keep} 保留", text[BASE + keep * 60] in got)
    for drop in (4, 6, 7):
        check(f"群聊 t={drop} 丢弃", text[BASE + drop * 60] not in got,
              f"却出现 {got.get(text[BASE + drop * 60])}")
    check("群聊 @我且未回复 → 待回", got[text[BASE + 11 * 60]][1] is True)
    for answered in (1, 8):
        check(f"群聊 t={answered} @我但已回复 → 不待回", got[text[BASE + answered * 60]][1] is False)
    for adjacent in (3, 5, 10):
        check(f"群聊 t={adjacent} 仅紧邻参与 → 不待回", got[text[BASE + adjacent * 60]][1] is False)


def test_private():
    print("[私聊] 对方最后发言才算待回，收尾客套不算")
    a = [msg(1, "孙", "那个校验加一下"), msg(2, "我", "好的"), msg(3, "孙", "OK")]
    b = [msg(1, "我", "在吗"), msg(2, "赵", "明天帮我处理下那个单子")]
    got = build([chat("wxid_a", "孙工私聊", a), chat("wxid_b", "赵私聊", b)])
    check("私聊 对方以 OK 收尾 → 不待回", got["那个校验加一下"][1] is False, f"实际 {got.get('那个校验加一下')}")
    check("私聊 对方留了个请求 → 待回", got["明天帮我处理下那个单子"][1] is True,
          f"实际 {got.get('明天帮我处理下那个单子')}")

    closers = ["好的", "好", "好了", "可以的", "可以了", "ok", "OK", "Okay", "收到", "谢谢", "嗯", "是的 ",
               "对的", "没问题。", "行"]
    leaks = ["明天帮我处理下那个单子", "好的那顺便把报价单也发我一下", "收到后告诉我一声",
             "可以的帮我看下这个", "好的我先看看", "可以帮我看下吗"]
    check("收尾语识别：全部命中", all(pipeline.is_closing(t) for t in closers),
          str([t for t in closers if not pipeline.is_closing(t)]))
    check("收尾语识别：不误伤请求", not any(pipeline.is_closing(t) for t in leaks),
          str([t for t in leaks if pipeline.is_closing(t)]))


def test_ignored_chat():
    print("[忽略会话] 整段退出统计")
    reset()
    items = [msg(1, "甲", "@小王 麻烦帮忙看一下这个接口问题")]
    check("忽略前有这条待办", "@小王 麻烦帮忙看一下这个接口问题" in build([chat("x@chatroom", "测试群", items)]))

    reset()
    pipeline.ignore_chat("测试群", "x@chatroom", "grp")
    check("忽略表落在当前数据目录", os.path.exists(pipeline.IGNORED))
    got = build([chat("x@chatroom", "测试群", items)], fresh=False)
    check("忽略后该会话不产待办", not got, f"实际 {got}")

    pipeline.restore_chat("测试群")
    got = build([chat("x@chatroom", "测试群", items)], fresh=False)
    check("恢复后待办回来", "@小王 麻烦帮忙看一下这个接口问题" in got, f"实际 {got}")


if __name__ == "__main__":
    test_group()
    test_private()
    test_ignored_chat()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项 / 共 {len(RESULTS)} 项 ❌")
        sys.exit(1)
    print(f"全部通过：{len(RESULTS)} 项 ✅")
