from __future__ import annotations

import json
from typing import Any


_TITLES = [
    "潮声初起",
    "旧信重逢",
    "雨夜来客",
    "灯火背后",
    "一封回信",
    "暗处的名字",
    "临海旧仓",
    "未说完的话",
    "逆风而行",
    "天亮以前",
    "被藏起的账本",
    "门后的脚步",
    "第二次选择",
    "无言的对望",
    "真相的一角",
    "失去的坐标",
    "夜航船",
    "共同的秘密",
    "决断时刻",
    "回声",
]


def _mock_body(chapter_number: int, sentences: int = 32) -> str:
    bank = [
        "清晨的雾从港口缓慢退去，石阶上还留着昨夜涨潮的水痕。",
        "林见夏把旧信纸摊在窗边，纸角已经被海风吹得发软。",
        "远处传来第一声汽笛，街角的早点铺也亮起了昏黄的灯。",
        "她没有立刻拆开那封信，只把指尖停在没有署名的封口上。",
        "周行舟推门进来时带着一身潮气，手里攥着一把生锈的钥匙。",
        "两个人隔着半张木桌对视，谁都没有先提起三年前那个雨夜。",
        "楼下忽然响起急促的脚步声，像有人正沿狭窄的楼道向上跑。",
        "林见夏把信纸折好，顺手压在了那本翻旧的航海日志下面。",
        "门被敲了三下，停了一拍，又轻轻敲了两下，这是旧日约定的暗号。",
        "周行舟抬手示意她别出声，自己则慢慢靠近门边那张褪色的椅子。",
        "门外的人只说了一句：潮退之后，旧仓库的钟会重新响起来。",
        "那句话像一粒石子落进水里，平静的表象从此生出一圈圈波纹。",
        "他们绕进后巷时，雨水正沿着瓦檐连成一道透明的帘子。",
        "仓库的铁门虚掩着，门缝里透出一点不属于这个清晨的光。",
        "墙上挂着的旧照片被人取走了一半，只剩下几枚生锈的图钉。",
        "地上散落着被撕碎的账页，墨迹遇到潮气已经晕成模糊的云。",
        "林见夏蹲下身，从桌脚旁捡起一枚刻着数字的铜扣。",
        "数字与信纸背面的落款一致，这让她第一次确定信并非偶然寄来。",
        "周行舟沉默片刻，说那位失踪的船主曾经欠下整条街一份人情。",
        "话音未落，仓库深处传来金属碰撞的回声，像有人在暗处关了门。",
        "他们沿着狭窄的通道继续向前，脚下的木板发出不安的吱呀声。",
        "通道尽头有一扇新换过的锁，锁孔周围却没有多少灰尘。",
        "林见夏想起信里那句没头没尾的提醒，终于明白它指向的不是地点。",
        "而是那个所有人都以为早已离开小城的人，以及一笔从未结清的账。",
        "光从高处的气窗斜落下来，照见墙上用粉笔写下的日期。",
        "日期正是明天，下面还跟着两个被反复描粗的字：别去。",
        "周行舟伸手擦去一半粉笔灰，却发现字迹下面还有一层更旧的刻痕。",
        "刻痕组成一副不完整的地图，最后停在一处被圈出的礁石旁。",
        "外头的雨声忽然小了，整座仓库安静得能听见彼此的呼吸。",
        "林见夏把地图记在心里，又把那张被撕碎的账页拼回了大半。",
        "他们决定先离开这里，却在转身时听见锁芯转动的声音。",
        "门从外面被打开，一个撑黑伞的人站在雨光里，脸上没有表情。",
        "那人把一份泛黄的航海日志放在门口，只说你们来晚了一天。",
        "日志最后一页夹着另一把钥匙，柄上刻着与铜扣相同的数字。",
        "周行舟认出了那个数字，却第一次没有把答案直接说出口。",
        "林见夏望着他，知道他隐瞒的事情已经开始影响两个人的判断。",
        "雨停之后，街上的水洼映出破碎的屋檐和匆匆走过的陌生人。",
        "回到住处，她把今天的发现按时间次序写满了一整张纸。",
        "纸上最后一个空位留给明天的日期，也留给那个撑黑伞的人。",
        "她把纸折成三折，放进贴身口袋，决定不等别人替她作决定。",
        "夜色降临时，港口尽头的旧钟果然响了一声，又很快被风吞没。",
    ]
    parts: list[str] = []
    for index in range(sentences):
        sentence = bank[index % len(bank)]
        parts.append(f"{sentence}")
        if index and index % 4 == 0:
            parts.append("\n\n")
    return f"这是第{chapter_number}章的演示正文。" + "".join(parts)


_ADDITION_BANK = [
    "林见夏把掌心贴在旧仓库潮湿的墙面上，顺着新裂纹摸到一处松动的砖缝。",
    "周行舟没有立刻回答，只把钥匙举到灯下，让齿尖那点新鲜的划痕露出来。",
    "远处传来渔船的柴油机声，节奏忽快忽慢，像有人隔着水面试探他们的耐心。",
    "那半张照片的背面还留着胶水，边缘粘着一根很细的蓝线，与信封封口一模一样。",
    "林见夏故意问起三年前的雨夜，周行舟抿紧嘴唇，握着钥匙的手却停了一瞬。",
    "砖缝后露出半截铅笔写的号码，最末一位被指甲刮掉，只能看出有人回来改过。",
    "两人把木板轻轻抬起，一股混着海盐和煤灰的潮气立刻从暗格里涌出来。",
    "周行舟低声提醒她别碰最上面的纸，可自己的袖口已经沾上了那层发白的灰。",
]


def _mock_addition(chapter_number: int, required_words: int, revision: int) -> str:
    target = max(120, int(required_words))
    paragraphs: list[str] = []
    current: list[str] = []
    count = 0
    index = 0
    while count < target and index < 80:
        sentence = _ADDITION_BANK[index % len(_ADDITION_BANK)]
        sentence += f"这是第{chapter_number}章第{revision}轮补写的第{index + 1}个细节。"
        current.append(sentence)
        count += sum(1 for char in sentence if "\u4e00" <= char <= "\u9fff")
        if len(current) == 2:
            paragraphs.append("".join(current))
            current = []
        index += 1
    if current:
        paragraphs.append("".join(current))
    return "\n\n".join(paragraphs)


def _mock_chapters(start: int, end: int) -> list[dict[str, Any]]:
    chapters = []
    for number in range(start, end + 1):
        base = _TITLES[(number - 1) % len(_TITLES)]
        current_title = base if number <= len(_TITLES) else f"{base}{number}"
        chapters.append(
            {
                "chapterNumber": number,
                "title": current_title,
                "core_event": f"第{number}章里，林见夏顺着线索追到旧码头，拿到能改变判断的新证据。",
                "emotional_arc": "从克制的怀疑，到愿意冒险求证",
                "chapter_goal": "推进线索，并让两位主角的信任出现新的裂缝或修复。",
                "reader_expectation": "读者期待旧信背后的真相，以及周行舟为何选择隐瞒。",
                "suspense_hook": "新证据指向一个不该在明天出现的人。",
                "ending_state": "两人拿到了线索，也意识到彼此仍有秘密。",
            }
        )
    return chapters


def _mock_plan(total: int, title: str) -> dict[str, Any]:
    return {
        "main_suspense": "三年前失踪的船主究竟留下了什么，为什么旧信会在此时寄到林见夏手里？",
        "world_rules": "故事发生在一座靠海的小城。旧港口正在改建，许多旧账随潮水被掩埋，但活下来的人仍守着各自的承诺。",
        "style_guide": "用具体动作和环境细节推动情节，对话短而克制。每章有一个小转折和一个明确的章末钩子。",
        "characters": [
            {
                "name": "林见夏",
                "role": "主角",
                "identity": "旧港修缮项目的资料整理员",
                "appearance": "常穿深蓝色外套，随身带一本磨旧的笔记本。",
                "personality": "谨慎、耐心，面对不公时很固执。",
                "contradiction": "想为父亲洗清罪名，却害怕真相证明自己记错了事，连最后的归属也失去。",
                "flaw": "习惯独自硬扛，不肯让人分担；越害怕连累别人，越会把关键线索攥在手里。",
                "habit": "被追问到私事时先把纸页边角对齐，再把话题拐回手里的活计。",
                "voice": "用词具体克制，对陌生人只答要点；对周行舟会先刺一句再给台阶，绝不直接说害怕。",
                "boundary": "绝不拿无辜者的安全换父亲的清白；若真相反噬父亲，她仍会选择交出证据。",
                "motivation": "在旧港改造动工前找到原始账册，替父亲洗清罪名并保住他留下的修船铺。",
                "fear": "最怕证明父亲确实有罪，也怕自己当年的记忆出了错；因此对亲近的人也只报进展，不肯交出证据。",
                "arc": "从回避冲突到主动追查，并学会接受他人的帮助。",
                "relationships": "周行舟的旧识，两人因三年前的事件产生隔阂。",
                "notes": "演示人物。",
            },
            {
                "name": "周行舟",
                "role": "搭档",
                "identity": "港务档案室临时管理员",
                "appearance": "身形清瘦，总带着一把旧钥匙。",
                "personality": "寡言，做事周全，容易把压力藏在心里。",
                "contradiction": "想坦白并弥补，却认定坦白会让林见夏再次离开，于是把保护做得像另一场隐瞒。",
                "flaw": "以“为你好”为名自作主张，凡事独自承担，结果让最需要知道的人最晚知道。",
                "habit": "一说谎就反复摩挲那把旧钥匙，被逼近真相时反而把话说得更短。",
                "voice": "对旁人客气得有距离，对林见夏用短句陈述事实，被追问时先沉默再转开；旧港行话只在放松时露出。",
                "boundary": "不会拿同伴自保；一旦林见夏生命受威胁，他会破例公开所有秘密，哪怕因此失去她。",
                "motivation": "赶在林见夏查到那页被撕掉的账目前，先找出能保她安全的证据，再亲口说出隐瞒。",
                "fear": "最怕林见夏知道三年前是他先松了手，再次不信他；于是把保护做得像另一场隐瞒。",
                "arc": "从独自承担到愿意把秘密交给同伴。",
                "relationships": "林见夏的旧识，掌握她不知道的一部分线索。",
                "notes": "演示人物。",
            },
        ],
        "foreshadowing_overview": "旧信没有署名；仓库墙上的日期指向明天；刻着数字的铜扣可能来自同一个失踪者。",
        "chapters": _mock_chapters(1, total),
    }


def mock_content(kind: str, context: dict[str, Any] | None = None) -> str:
    ctx = context or {}
    if kind == "plan":
        total = int(ctx.get("total_chapters", 1))
        phase = ctx.get("phase")
        if phase == "chapters":
            start = int(ctx.get("chapter_start", 1))
            end = int(ctx.get("chapter_end", start))
            return json.dumps({"chapters": _mock_chapters(start, end)}, ensure_ascii=False)
        plan = _mock_plan(total, str(ctx.get("title", "")))
        if phase == "blueprint":
            plan.pop("chapters", None)
            count = max(1, int(ctx.get("range_count", 1)))
            plan["story_arcs"] = [
                {
                    "title": f"潮声阶段{index + 1}",
                    "summary": "林见夏与周行舟围绕旧信继续追查，线索增加但也让彼此的秘密浮出水面。",
                    "key_events": ["找到与旧信同源的新证据", "同行者之间出现信任裂痕或修复"],
                    "ending_state": "线索指向下一处旧码头，但关键证人仍藏在暗处。",
                }
                for index in range(count)
            ]
        return json.dumps(plan, ensure_ascii=False)
    if kind == "draft":
        number = int(ctx.get("chapter_number", 1))
        return json.dumps(
            {
                "opening": "第一声汽笛穿过晨雾，林见夏在窗边拆开没有署名的信。她不知道，信里提到的旧码头正有人等她。",
                "body": _mock_body(number),
                "ending_hook": "门外传来约定好的两下敲门声，可三年前知道这个暗号的人明明已经不在了。",
                "notes": {
                    "next_preview": "她决定按信中的地址去旧仓库。",
                    "foreshadowing": "没有署名的信，以及只有旧人才知道的敲门暗号。",
                    "new_terms": "旧港修缮项目：正在改造港口的公共工程。",
                },
            },
            ensure_ascii=False,
        )
    if kind == "addition":
        number = int(ctx.get("chapter_number", 1))
        required_words = int(ctx.get("required_words", 360))
        revision = int(ctx.get("revision", 2))
        return json.dumps(
            {
                "addition": _mock_addition(number, required_words, revision),
                "change_note": "演示模式：只补写新的动作、对话与现场细节。",
            },
            ensure_ascii=False,
        )
    if kind in {"expand", "repair", "polish"}:
        number = int(ctx.get("chapter_number", 1))
        minimum = int(ctx.get("minimum_words", 600))
        extra = max(12, min(90, minimum // 20 + 8))
        return json.dumps(
            {
                "opening": "第一声汽笛穿过晨雾，林见夏在窗边拆开没有署名的信。她不知道，信里提到的旧码头正有人等她。",
                "body": _mock_body(number, extra),
                "ending_hook": "门外传来约定好的两下敲门声，可三年前知道这个暗号的人明明已经不在了。",
                "notes": {
                    "next_preview": "她决定按信中的地址去旧仓库。",
                    "foreshadowing": "没有署名的信，以及只有旧人才知道的敲门暗号。",
                    "new_terms": "旧港修缮项目：正在改造港口的公共工程。",
                },
                "change_note": "演示模式：补足段落并加强章末钩子。",
            },
            ensure_ascii=False,
        )
    if kind == "summary":
        number = int(ctx.get("chapter_number", 1))
        return json.dumps(
            {
                "chapter_summary": f"第{number}章中，林见夏收到旧信并前往旧码头，与周行舟一起找到新线索。",
                "key_events": ["林见夏收到没有署名的信", "两人在仓库找到铜扣和被撕碎的账页"],
                "character_states": "林见夏更加坚定追查；周行舟仍在隐瞒一部分往事。",
                "new_settings": "旧港修缮项目与三年前的失踪案有关。",
                "open_threads": "撑黑伞的人是谁，铜扣上的数字代表什么。",
            },
            ensure_ascii=False,
        )
    if kind == "test":
        return "模拟模型连接成功。"
    if kind == "calendar":
        return json.dumps(
            {
                "windows": [
                    {"time_window": "清晨六点至七点", "conflict": "追查线索与避开熟人的两难", "hook": "发现码头值班记录少了一页"},
                    {"time_window": "午间十二点至一点", "conflict": "账本上的数字与记忆不符", "hook": "一位本不该出现的人打来电话"},
                    {"time_window": "夜里九点至十点", "conflict": "信任与隐瞒的冲突", "hook": "旧钟再次响起"},
                ]
            },
            ensure_ascii=False,
        )
    return json.dumps({"message": "无可用演示数据"}, ensure_ascii=False)
