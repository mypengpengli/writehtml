"""Browser checks using the isolated server and database from test_workspace_ui."""
from pathlib import Path

from docx import Document
from playwright.sync_api import expect


def check_editor_flow(browser, base, db, output):
    uid = db.create_user("writer", "UiTestPass123!")["id"]
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.locator("#user").fill("writer")
    page.locator("#pwd").fill("UiTestPass123!")
    page.locator("#pwd").press("Enter")
    text = page.locator("#content")
    expect(page.locator("#startWriting")).to_be_visible()
    expect(text).to_be_disabled()
    page.screenshot(path=output / "first-work.png")
    page.locator("#startWriting").click()
    page.locator("#askInput").fill("雾港来信")
    page.locator("#askOk").click()
    expect(page.locator("#chapTitle")).to_have_value("第一章")
    expect(text).to_be_focused()
    first = page.evaluate("currentChapterId")
    text.fill("林晚  🌊\n 林晚")
    page.keyboard.press("Control+k")
    page.locator("#commandInput").fill("新建章节")
    page.locator("#commandInput").press("Enter")
    page.locator("#askInput").fill("雨夜来信")
    page.locator("#askOk").click()
    expect(page.locator("#chapTitle")).to_have_value("雨夜来信")
    second = page.evaluate("currentChapterId")
    text.fill("门缝下有一封信。")
    assert page.evaluate("flushEditorSave()")
    expect(page.locator("#wc")).to_contain_text("全文 13 字")

    # Force stale A to arrive after B, and again after a newer A.
    for target in (second, first):
        page.evaluate("""cid => {
          window.releaseOld = null;
          const realApi = api;
          api = async (path, opts) => {
            if (path !== '/api/chapters/' + cid) return realApi(path, opts);
            api = realApi;
            const stale = await realApi(path, opts);
            await new Promise(resolve => window.releaseOld = resolve);
            return {...stale, title:'过期', content:'过期', notes:'过期'};
          };
          window.oldLoad = selectChapter(cid);
        }""", first)
        page.wait_for_function("!!window.releaseOld")
        expect(text).to_be_disabled()
        page.evaluate("cid => selectChapter(cid)", second)
        if target == first:
            page.evaluate("cid => selectChapter(cid)", first)
        page.evaluate("async () => { releaseOld(); await oldLoad; }")
        expected = db.get_chapter(target, uid)
        expect(text).to_have_value(expected["content"])
        expect(page.locator("#chapTitle")).to_have_value(expected["title"])
        expect(page.locator("#notes")).to_have_value("")
        expect(page.locator("#wc")).to_contain_text("全文 13 字")
    text.evaluate("el => el.setSelectionRange(2,2)")
    page.reload()
    expect(text).to_have_value("林晚  🌊\n 林晚")
    assert text.evaluate("el => el.selectionStart") == 2

    # Failure of both storage layers must never claim a draft was saved.
    endpoint = f"**/api/chapters/{first}"
    page.route(endpoint, lambda route: route.abort())
    page.evaluate("""() => {
      window.originalSet = Storage.prototype.setItem;
      Storage.prototype.setItem = () => { throw new Error('quota'); };
    }""")
    text.fill("断网稿件")
    downloads = []
    page.on("download", lambda item: downloads.append(item))
    page.evaluate("exportChap('txt')")
    expect(page.locator("#saveNotice")).to_contain_text("同步和暂存都失败")
    assert not downloads
    page.evaluate("() => { Storage.prototype.setItem = originalSet; }")
    text.fill("可恢复草稿")
    assert not page.evaluate("flushEditorSave()")
    expect(page.locator("#saveNotice")).to_contain_text("已在本机暂存")
    page.unroute(endpoint)
    page.reload()
    expect(text).to_have_value("可恢复草稿")
    assert page.evaluate("flushEditorSave()")
    assert db.get_chapter(first, uid)["content"] == "可恢复草稿"

    for fmt in ("txt", "docx", "work-txt", "work-docx"):
        tail = "最后一句 " + fmt
        text.fill("林晚🌊林晚\n" + tail)
        page.locator(".menu-wrap > button").first.click()
        page.locator("#moreMenu summary").filter(has_text="导出").click()
        with page.expect_download() as download:
            page.locator(f"""#moreMenu [onclick*="exportChap('{fmt}')"]""").click()
        file = Path(download.value.path())
        exported = ("\n".join(p.text for p in Document(file).paragraphs)
                    if fmt.endswith("docx") else file.read_text("utf-8-sig"))
        assert tail in exported, fmt
        assert ("门缝下有一封信。" in exported) == fmt.startswith("work-")
    assert db.get_chapter(second, uid)["content"] == "门缝下有一封信。"

    for width in (320, 360, 390, 430):
        page.set_viewport_size({"width": width, "height": 760})
        text.evaluate("el => { el.focus(); el.setSelectionRange(0,0); updateSelectionTools(); }")
        y = text.bounding_box()["y"]
        if width == 320:
            page.screenshot(path=output / "writing-320.png")
        text.evaluate("el => { el.setSelectionRange(4,6); updateSelectionTools(); }")
        assert abs(text.bounding_box()["y"] - y) < 2
        assert page.locator("#selectionTools").evaluate("""el => el.scrollWidth <= el.clientWidth &&
          [...el.querySelectorAll('button')].every(b => b.offsetHeight >= 40 &&
            b.getBoundingClientRect().right <= innerWidth && b.getBoundingClientRect().left >= 0)""")
        page.screenshot(path=output / f"selection-{width}.png")
    expect(page.locator("#rwStyle")).to_be_hidden()
    page.locator('#selectionTools [data-label="改写"]').click()
    expect(page.locator("#rwStyle")).to_be_visible()
    page.route("**/api/process", lambda r: r.fulfill(status=503, json={"detail": "模型暂不可用"}))
    page.locator("#rewriteOverlay .btn-primary").click()
    expect(page.locator("#editNotice")).to_contain_text("模型暂不可用")
    page.unroute("**/api/process")
    page.route("**/api/process", lambda r: r.fulfill(json={"result": "小晚"}))
    page.locator("#editAction").click()
    expect(page.locator("#editReviewDrawer")).to_be_visible()
    page.keyboard.press("Escape")
    expect(text).to_be_focused()
    original = text.input_value()
    page.locator('#selectionTools [data-label="缩写"]').click()
    expect(page.locator("#editReviewDrawer")).to_be_visible()

    # Persist the actual proposal, skipping the external model analysis step.
    def apply(route):
        data = route.request.post_data_json
        result = db.apply_chapter_edit_proposal(first, uid, data["base_content"], data["operation"],
                                                data["result"], data["mode"], data["old_text"],
                                                data["start"], data["end"])
        route.fulfill(json=result)

    page.route("**/edit-proposals/apply", apply)
    page.locator("#editReviewApplyBtn").click()
    expect(text).to_have_value(original.replace("🌊林晚", "🌊小晚"))
    page.locator("#editAction").click()
    expect(text).to_have_value(original)
    assert page.evaluate("flushEditorSave()")
    assert db.get_chapter(first, uid)["content"] == original
    page.set_viewport_size({"width": 1440, "height": 900})
    # A newer server version should bring up a conflict, never a stale download.
    db.update_chapter(first, uid, None, "来自另一台设备", None)
    text.fill("本机另一份稿件")
    page.evaluate("() => { window.pendingExport = exportChap('work-docx'); }")
    expect(page.locator("#editorConflictOverlay")).to_be_visible()
    page.get_by_role("button", name="稍后处理").click()
    page.evaluate("pendingExport")
    assert len(downloads) == 4
    expect(page.locator("#saveWarning")).to_contain_text("冲突未处理")
    page.locator("#saveNotice button").first.click()
    page.get_by_role("button", name="采用服务器版本").click()
    expect(text).to_have_value("来自另一台设备")
    expect(page.locator("#saveNotice")).to_be_hidden()

    work = page.evaluate("currentWorkId")
    other = db.create_work(uid, "南岸旧事")["id"]
    page.evaluate("loadWorks()")
    page.evaluate("""wid => {
      const realApi = api;
      api = async (path, opts) => {
        if (path !== '/api/works/' + wid + '/chapters') return realApi(path, opts);
        api = realApi;
        await new Promise(resolve => window.releaseList = resolve);
        return [];
      };
      window.oldWork = selectWork(wid);
    }""", other)
    page.wait_for_function("!!window.releaseList")
    page.evaluate("wid => selectWork(wid)", work)
    page.evaluate("async () => { releaseList(); await oldWork; }")
    expect(text).to_have_value("来自另一台设备")
    page.evaluate("wid => selectWork(wid)", other)
    expect(text).to_be_disabled()
    expect(page.locator("#startWriting")).to_have_text("写第一章")
    page.route(endpoint, lambda r: r.abort())
    page.evaluate("wid => selectWork(wid)", work)
    expect(text).to_be_disabled()
    expect(page.locator("#startWriting")).to_have_text("重新加载")
    page.unroute(endpoint)
    page.locator("#startWriting").click()
    expect(text).to_have_value("来自另一台设备")
    check_canvas(page, db, uid, work, first, second, output)
    assert not errors, errors
    page.context.close()
    print("Editor flow passed: onboarding, races, recovery, four exports, mobile selection and review undo")


def check_canvas(page, db, uid, work, first, second, output):
    """Use a short manuscript to verify disclosure, navigation and the two state views."""
    story = ("　　夜里十一点，雨停了。\n\n"
             "　　林晚在门缝下发现了一封信。信封是干的，封口处压着一道浅浅的指印。她把信拿到灯下，认出了父亲的字。\n\n"
             "　　“明早六点，别让渡船离岸。”\n\n"
             "　　港口的钟响了一声。隔着起雾的窗玻璃，她看见灯塔亮了。三短，一长。\n\n"
             "　　那是十年前，父亲最后一次出海时教给她的暗号。")
    db.update_chapter(first, uid, "门缝下的信", story, None)
    lead = db.create_entity(work, uid, "林晚", "人物", "档案修复师，认得父亲的笔迹", "")
    db.create_entity(work, uid, "许舟", "人物", "守塔人，十年来从未离开北岸", "")
    db.create_entity(work, uid, "沈青", "人物", "渡船船长，保管着旧航海日志", "")
    for category, name, summary in [
        ("location", "北岸灯塔", "每晚十一点熄灯，只有雾夜例外"),
        ("location", "旧信局", "封存了十年前最后一批寄往海岛的信"),
        ("rule", "潮汐邮路", "大潮退去后，旧信才会送达"),
        ("item", "航海日志", "末页缺了一张，纸边残留着海盐"),
    ]:
        db.save_production_card(work, uid, dict(category=category, name=name, summary=summary))
    db.save_production_scene(first, uid, dict(title="迟到十年的信", summary="雨停后，林晚认出信封上父亲的笔迹。"))
    db.save_production_scene(first, uid, dict(title="灯塔的暗号", summary="本该熄灭的灯塔发出三短一长的信号。"))
    db.create_character_state_version(lead["id"], uid, first, {"location": "旧信局", "goal": "阻止渡船离岸"}, "收到父亲的信")
    book = db.create_story_plan_node(work, uid, dict(node_type="book", title="雾港来信", summary="追查失踪十年的父亲"))
    volume = db.create_story_plan_node(work, uid, dict(node_type="volume", title="第一卷 · 退潮", parent_id=book["id"],
                                                      summary="解读旧信里的警告"))
    for cid, title, goal in [(first, "门缝下的信", "认出父亲的笔迹"), (second, "雨夜来信", "追查信件的来路")]:
        db.create_story_plan_node(work, uid, dict(node_type="chapter", title=title, goal=goal,
                                                parent_id=volume["id"], chapter_id=cid))
    page.reload(wait_until="networkidle")
    expect(page.locator("#content")).to_have_value(story)
    page.screenshot(path=output / "manuscript.png", animations="disabled")
    page.locator("#editorAttentionBtn").click()
    expect(page.locator("#chapterGraphSwitch")).to_be_visible()
    expect(page.locator("#chapterPlanDetails")).to_be_hidden()
    page.screenshot(path=output / "chapter-state.png", animations="disabled")
    page.locator("#chapterGraphSwitch").click()
    expect(page.locator(".character-flow-graph")).to_be_visible()
    expect(page.locator(".char-flow-lane")).to_have_count(1)
    page.wait_for_timeout(120)
    page.screenshot(path=output / "chapter-state-flow.png", animations="disabled")
    page.locator("#chapterGraphSwitch").click()
    page.locator(".chapter-plan-toggle").click()
    expect(page.locator("#chapterPlanDetails")).to_contain_text("认出父亲的笔迹")
    page.locator("#productionCanonBtn").click()
    expect(page.locator(".overview-resource-card")).to_have_count(7)
    expect(page.locator("#canvasProgress")).to_be_hidden()
    page.locator("#productionMoreMenu summary").click()
    page.locator("#writingGuideFlow").click()
    expect(page.locator("#canvasProgress")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#canvasProgress")).to_be_hidden()
    page.mouse.move(1, 1)
    page.screenshot(path=output / "world.png", animations="disabled")
    page.locator("#productionPlanBtn").click()
    expect(page.locator("#storyPlanTreePane")).to_be_hidden()
    expect(page.locator(".story-plan-route-row")).to_have_count(4)
    page.locator("#storyPlanFilterSelect").select_option("chapter")
    expect(page.locator(".story-plan-route-row")).to_have_count(2)
    page.locator("#storyPlanFilterSelect").select_option("all")
    page.locator(".story-plan-route-main").filter(has_text="门缝下的信").click()
    expect(page.locator("#storyPlanConflict")).to_be_hidden()
    expect(page.locator(".story-plan-route-row.current")).to_have_count(1)
    page.mouse.move(1, 1)
    page.screenshot(path=output / "plot.png", animations="disabled")
    page.locator("#storyPlanSandboxBtn").click()
    expect(page.locator("#storyPlanSandboxHost .sandbox-shell")).to_be_visible()
    page.wait_for_timeout(150)
    page.screenshot(path=output / "plot-sandbox-embedded.png", animations="disabled")
    page.locator("#storyPlanRouteBtn").click()
    page.locator(".story-plan-route-main").filter(has_text="门缝下的信").click()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".story-plan-action-menu summary").click()
    expect(page.get_by_text("从当前规划推演", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    page.locator(".story-plan-action-menu summary").blur()
    page.mouse.move(1, 1)
    page.screenshot(path=output / "plot-phone.png", animations="disabled")
