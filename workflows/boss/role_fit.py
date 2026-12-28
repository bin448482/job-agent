"""按画像职业方向与岗位材料做确定性岗位匹配分级（matched/uncertain/mismatch）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

GRADE_MATCHED = "matched"
GRADE_UNCERTAIN = "uncertain"
GRADE_MISMATCH = "mismatch"

# 招聘岗位中明确的非目标职业类别；命中且无明确目标技术角色时判为 mismatch。
_TEACHING_TRAINING = re.compile(
    r"(?:英语|英文|外语|双语|学科|少儿|青少年|成人|中学|高中|初中|小学|留学|口语|雅思|托福|"
    r"数学|语文|物理|化学|美术|音乐|舞蹈|书法)"
    r"[^，。；;！？!?\n]{0,12}?(?:教师|老师|讲师|助教|教研|教学|培训师|外教|导师|tutor|"
    r"teacher|instructor|lecturer|mentor)|"
    r"(?:招聘|诚聘|诚招|招收|聘请|岗位|职位|任职|职责|负责|担任|教授|讲授|辅导|授课|讲课|教务)"
    r"[^，。；;！？!?\n]{0,24}?(?:教师|老师|讲师|助教|教研|教学管理|教学主管|教务|"
    r"课程顾问|班主任|培训师|授课|教学|课程研发|课程设计|课程开发|导师|校长|院长|"
    r"tutor|teacher|instructor|curriculum|lesson|mentor)|"
    r"(?:教学管理|教学主管|教务管理|课程顾问|班主任|英语培训师|培训讲师|企业培训师|"
    r"培训师|学科教师|英语教师|英语老师|课程研发|课程设计|课程开发|校长|副校长|院长|"
    r"副院长|在线导师|兼职导师|辅导老师|社群运营老师|运营老师|tutor|teacher|instructor|"
    r"mentor|lecturer|trainer|curriculum|教研员|教研经理|教研组长|招生顾问|招生老师|"
    r"教育顾问|学习顾问|学习管理师|伴学|督学|助教|讲师)|"
    r"(?:英语|英文|外语|学科|青少年|少儿|成人|留学|早教)[^，。；;！？!?\n]{0,10}?"
    r"(?:培训|辅导|教育|课程)",
    re.IGNORECASE,
)
_SALES_COMMISSION = re.compile(
    r"(?:销售|渠道(?:销售|经理|总监|专员|代表|合作|拓展)?|城市经理|区域经理|招商|代理商?|"
    r"加盟|退税|二次退税|个税|保险(?:顾问|代理|经纪|销售|规划师|业务|公司|集团)|经纪人|"
    r"业务员|业务经理|客户经理|(?<![A-Za-z])BD(?![A-Za-z])|商务拓展|市场拓展|地推|电销|"
    r"电话销售|网络销售|微商|兼职|副业|无责底薪|提成|高提成|按单提成|日结|时薪|"
    r"按单结算|分销|带货|直播带货|拉新)",
    re.IGNORECASE,
)
_CUSTOMER_SERVICE = re.compile(
    r"(?:客服|客户服务|售后|客诉|投诉处理|呼叫中心|接线员|社群运营|社区运营|用户运营|"
    r"内容运营|渠道运营|电商运营|店铺运营|直播运营|新媒体运营|短视频运营|私域运营|"
    r"活动运营|运营专员|运营助理|群运营|内容审核|审核专员|在线客服|电话客服|"
    r"售后服务|售后技术支持|售后工程师|维修|安装工程师|门店|店员|导购|营业员)",
    re.IGNORECASE,
)
_NON_TARGET_ROLE = re.compile(
    r"(?:校长|副校长|院长|副院长|店长|城市经理|区域经理|销售总监|销售经理|渠道经理|"
    r"运营总监|运营经理|市场经理|市场总监|招生|行政|人事|(?<![A-Za-z])HRBP(?![A-Za-z])|"
    r"招聘专员|财务|会计|出纳|法务|文员|前台|秘书|采购|供应链|物流|仓管|司机|保安|"
    r"保洁|厨师|月嫂|护理|助理)",
    re.IGNORECASE,
)
_MISMATCH_CATEGORIES = (
    ("teaching_training", _TEACHING_TRAINING),
    ("sales_commission", _SALES_COMMISSION),
    ("customer_service", _CUSTOMER_SERVICE),
    ("non_target_function", _NON_TARGET_ROLE),
)

# 画像事实里的技术职业方向证据；语言能力事实即使包含英文也不单独作为方向。
_TECH_CAREER = re.compile(
    r"(?:(?<![A-Za-z])AI(?![A-Za-z])|人工智能|机器学习|深度学习|大模型|(?<![A-Za-z])LLM(?![A-Za-z])|"
    r"(?<![A-Za-z])Agents?(?![A-Za-z])|智能体|软件|后端|前端|全栈|服务端|客户端|算法|架构|"
    r"研发|开发|工程师|程序员|计算机|Python|Java|Golang|(?<![A-Za-z])Go(?![A-Za-z])|C\+\+|"
    r"JavaScript|TypeScript|SQL|Linux|云原生|微服务|(?<![A-Za-z])API(?![A-Za-z])|数据库|"
    r"数据分析|数据工程|数据科学|测试开发|DevOps|嵌入式|神经网络|NLP|计算机视觉|推荐系统|"
    r"搜索|back[- ]?end|front[- ]?end|full[- ]?stack|software|developer|engineer|algorithm|"
    r"machine\s+learning|deep\s+learning)",
    re.IGNORECASE,
)
_LANGUAGE_CAPABILITY = re.compile(
    r"(?:英语|英文|外语|口语|English)"
    r"[^。；;\n]{0,24}?(?:面试|工作语言|沟通|交流|读写|听说|口语|流利|良好|熟练|"
    r"可作为|可以作为|可用|使用|水平|能力|证书|雅思|托福|四六级|六级|四级|专四|专八)|"
    r"(?:可作为|可以作为|可以|能够|能|可使用)[^。；;\n]{0,10}?(?:英语|英文|外语)"
    r"(?:面试|沟通|工作语言|交流)?|"
    r"(?:雅思|托福|TOEFL|IELTS|CET-?[46]|专业[四八]级)",
    re.IGNORECASE,
)
# 明确的技术目标岗位（AI Agent/大模型/算法/后端/全栈/数据/架构/FDE/技术负责人/CTO/AI 技术产品）。
_CLEAR_TECH_ROLE = re.compile(
    r"(?:(?<![A-Za-z])AI(?![A-Za-z])|人工智能|大模型|(?<![A-Za-z])LLM(?![A-Za-z])|"
    r"(?<![A-Za-z])Agents?(?![A-Za-z])|智能体|机器学习|深度学习|算法|后端|前端|全栈|"
    r"服务端|客户端|数据(?:开发|工程|分析|挖掘|科学|架构|平台)|软件|系统架构|架构|架构师|"
    r"云原生|高性能计算|(?<![A-Za-z])HPC(?![A-Za-z]))"
    r"[^，。；;！？!?\n]{0,18}?(?:工程师|开发|研发|算法|架构师|科学家|专家|负责人|经理|总监|"
    r"主管|岗位|职位|方向|实习生|校招|社招|应用|设计师?)|"
    r"(?:后端|前端|全栈|服务端|客户端|数据|算法|软件|(?<![A-Za-z])AI(?![A-Za-z])|人工智能|"
    r"大模型|(?<![A-Za-z])LLM(?![A-Za-z])|(?<![A-Za-z])Agents?(?![A-Za-z])|智能体|系统|"
    r"平台|云原生|DevOps|架构)[ \t]*(?:开发|工程师|研发|架构师|算法|岗|岗位|方向|科学|工程)|"
    r"(?:架构师|系统架构师|软件工程师|研发工程师|开发工程师|算法工程师|数据工程师|"
    r"数据分析师|数据科学家|数据架构师|AI工程师|人工智能工程师|大模型工程师|机器学习工程师|Agent开发工程师|"
    r"智能体开发工程师|后端开发工程师|前端开发工程师|全栈开发工程师|FDE|现场部署工程师|"
    r"解决方案架构师|技术负责人|研发负责人|技术总监|技术经理|技术专家|CTO|首席技术官|"
    r"技术合伙人)|"
    r"(?:(?<![A-Za-z])AI(?![A-Za-z])|人工智能|大模型|(?<![A-Za-z])LLM(?![A-Za-z])|"
    r"(?<![A-Za-z])Agents?(?![A-Za-z])|智能体|算法|数据|技术)[ \t]*(?:技术)?[ \t]*"
    r"(?:产品经理|产品总监|产品负责人|产品专家|产品)",
    re.IGNORECASE,
)
_PRODUCT_ROLE = re.compile(
    r"(?:产品(?:经理|总监|负责人|专家|专员|主管|规划师)|产品运营)", re.IGNORECASE,
)
_TECH_PRODUCT = re.compile(
    r"(?:(?<![A-Za-z])AI(?![A-Za-z])|人工智能|大模型|(?<![A-Za-z])LLM(?![A-Za-z])|"
    r"(?<![A-Za-z])Agents?(?![A-Za-z])|智能体|算法|数据|技术|研发|软件)[ \t]*(?:技术)?[ \t]*"
    r"(?:产品经理|产品总监|产品负责人|产品专家|技术产品|产品)",
    re.IGNORECASE,
)
_HARDWARE_ROLE = re.compile(
    r"(?:硬件|电路|(?<![A-Za-z])PCB(?![A-Za-z])|单片机|固件|驱动开发|底层驱动|射频|"
    r"结构工程师|光学|电源|机顶盒|路由器|交换机|电视硬件|TV[ \t]*硬件|芯片|FPGA|DSP|"
    r"模组|产线|工艺工程师|可靠性测试)",
    re.IGNORECASE,
)
_OUTSOURCING = re.compile(
    r"(?:外包|劳务派遣|派遣|驻场|人力外包|项目外包|合同制|短期合同|第三方签约|劳务合同)",
    re.IGNORECASE,
)
_OPERATIONS_BOUNDARY = re.compile(
    r"(?:运维(?:工程师|开发|经理|主管|专员|岗|方向)?|系统运维|网络运维|IT运维|桌面运维|"
    r"服务器运维|实施工程师|实施顾问|交付工程师|技术支持工程师|技术支持|售前工程师|"
    r"售前顾问|DevOps)",
    re.IGNORECASE,
)
_PARTNER_UNDEFINED = re.compile(
    r"(?:联合创始人|创始合伙人|事业合伙人|合伙人|股东|联合发起人)", re.IGNORECASE,
)
_RECRUIT_SIGNAL = re.compile(
    r"(?:招聘|诚聘|诚招|急招|在招|招收|聘请|岗位职责|职位描述|工作内容|任职要求|岗位要求|"
    r"有(?:个|一份|一个)?岗位|岗位(?:在招|正在招聘|招)|新岗位|"
    r"(?:可以|想|方便)?聊聊[^。！？!?\n]{0,6}岗位|岗位[^。！？!?\n]{0,6}聊聊|"
    r"我们(?:这边|这里|公司)?(?:有|在招|需要)(?:个|一名|一位)?[^。！？!?\n]{0,8}(?:岗位|职位))",
    re.IGNORECASE,
)
_ROLE_CONTEXT_FREE_REQUEST = re.compile(
    r"(?:交换|互加|添加|加)(?:一下)?(?:微信|电话|手机号|联系方式)|"
    r"(?:微信|电话|手机号|联系方式).{0,8}(?:是否同意|交换|互换)|"
    r"(?:附件)?简历.{0,12}(?:是否同意|发来|发送|提供|上传|给我)|"
    r"(?:我想要|想要).{0,12}(?:简历|附件|微信|电话|联系方式)",
    re.IGNORECASE,
)
_SALARY_RANGE = re.compile(
    r"(?P<low>\d+(?:\.\d+)?)\s*(?:[kK千])?\s*[-~到至]\s*"
    r"(?P<high>\d+(?:\.\d+)?)\s*[kK千]"
)
_SALARY_FROM = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*[kK千]\s*(?:以上|起)"
)
_SALARY_SINGLE = re.compile(r"(?<!\d)(?P<value>\d+(?:\.\d+)?)\s*[kK千](?![A-Za-z])")
_EXPECTED_SALARY_FACT = re.compile(
    r"(?:期望|预期|目标|要求|理想)[^。；;\n]{0,16}?(?:薪资|月薪|年薪|工资|待遇|package)"
    r"[^。；;\n]{0,20}?(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>[kK千万])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RoleFitEvaluation:
    """保存确定性岗位匹配分级、稳定类别及关键信号，不含原始聊天/画像正文。"""

    grade: str
    category: str
    has_role_signal: bool = False
    has_tech_direction: bool = False
    has_language_fact: bool = False
    below_salary_floor: bool = False


def _is_language_only_text(text: str) -> bool:
    """判断一条画像事实是否只说明语言能力，不构成职业方向证据。"""

    return (
        bool(_LANGUAGE_CAPABILITY.search(text))
        and not _TECH_CAREER.search(text)
        and not _TEACHING_TRAINING.search(text)
    )


def _salary_ceiling(text: str) -> float | None:
    """从岗位与招聘消息中解析唯一明确的薪资上限（单位千）；歧义返回 None。"""

    ranges: set[tuple[float, float]] = set()
    for match in _SALARY_RANGE.finditer(text):
        low = float(match.group("low"))
        high = float(match.group("high"))
        if high < low:
            low, high = high, low
        ranges.add((low, high))
    if len(ranges) == 1:
        return next(iter(ranges))[1]
    if len(ranges) > 1:
        return None
    if _SALARY_FROM.search(text):
        return None
    singles = {float(match.group("value")) for match in _SALARY_SINGLE.finditer(text)}
    if len(singles) == 1:
        return next(iter(singles))
    return None


def _expected_salary_floor(texts: Iterable[str]) -> int | None:
    """从画像事实中保守解析明确的期望薪资底线（单位千），仅作兜底。"""

    values: list[int] = []
    for text in texts:
        for match in _EXPECTED_SALARY_FACT.finditer(text):
            try:
                value = float(match.group("value"))
            except ValueError:
                continue
            if match.group("unit") == "万":
                value *= 10
            if value >= 1:
                values.append(int(value))
    return max(values) if values else None


def evaluate_role_fit(
    fact_texts: Iterable[str],
    *,
    job_title: str | None = "",
    job_company: str | None = "",
    job_description: str | None = "",
    job_salary: str | None = "",
    recruiter_title: str | None = "",
    message_texts: Iterable[str] = (),
    salary_floor_k: int | None = None,
) -> RoleFitEvaluation:
    """结合画像职业方向与岗位标题/公司/职责/薪资/HR 消息做保守分级。

    返回 ``mismatch``（明确非目标职业类别或薪资条件明显不符）、``uncertain``
    （泛岗位/信息不足/边界职能/外包或硬件缺经历/无岗位上下文的纯联系方式或附件请求卡，
    不自动 interested）或 ``matched``（目标技术岗位，或没有岗位方向信号且画像有技术
    方向的普通对话）。仅含语言能力事实或画像没有明确职业方向时不会自动判为 matched。
    """

    texts = [str(value) for value in fact_texts if isinstance(value, str) and value.strip()]
    has_language_fact = any(_is_language_only_text(text) for text in texts)
    has_tech_direction = any(
        not _is_language_only_text(text) and _TECH_CAREER.search(text)
        for text in texts
    )

    parts = [
        value for value in (
            job_title, job_company, job_description, job_salary, recruiter_title,
            *message_texts,
        )
        if isinstance(value, str) and value.strip()
    ]
    scope = "\n".join(parts)
    ceiling = _salary_ceiling(scope)
    effective_floor = salary_floor_k
    if not isinstance(effective_floor, int) or isinstance(effective_floor, bool) or effective_floor <= 0:
        effective_floor = _expected_salary_floor(texts)
    below_salary_floor = (
        isinstance(effective_floor, int)
        and not isinstance(effective_floor, bool)
        and effective_floor > 0
        and ceiling is not None
        and ceiling < effective_floor
    )

    mismatch_category = next(
        (name for name, pattern in _MISMATCH_CATEGORIES if pattern.search(scope)),
        None,
    )
    clear_tech_role = bool(_CLEAR_TECH_ROLE.search(scope))
    tech_product = bool(_TECH_PRODUCT.search(scope))
    product_role = bool(_PRODUCT_ROLE.search(scope))
    hardware_role = bool(_HARDWARE_ROLE.search(scope))
    outsourcing = bool(_OUTSOURCING.search(scope))
    operations = bool(_OPERATIONS_BOUNDARY.search(scope))
    partner = bool(_PARTNER_UNDEFINED.search(scope))
    context_role = bool(
        isinstance(job_title, str) and job_title.strip()
        or isinstance(job_description, str) and job_description.strip()
    )
    role_signal = bool(
        context_role
        or mismatch_category
        or clear_tech_role
        or tech_product
        or product_role
        or hardware_role
        or outsourcing
        or operations
        or partner
        or _RECRUIT_SIGNAL.search(scope)
    )

    # 先做岗位自身分级；硬件/外包/低薪仅在缺乏目标技术内容时保守覆盖，
    # 明确目标技术岗位仍走正常 interested/动作合同（薪资底线由既有逻辑另行处理）。
    if below_salary_floor and not (clear_tech_role or tech_product):
        if mismatch_category and not clear_tech_role:
            grade, category = GRADE_MISMATCH, mismatch_category
        else:
            grade, category = GRADE_MISMATCH, "below_salary_floor"
    elif hardware_role:
        grade, category = GRADE_UNCERTAIN, "hardware_gap"
    elif outsourcing:
        grade, category = GRADE_UNCERTAIN, "outsourcing_contract"
    elif mismatch_category and not clear_tech_role:
        grade, category = GRADE_MISMATCH, mismatch_category
    elif mismatch_category and clear_tech_role:
        grade, category = GRADE_UNCERTAIN, "mixed_role_signals"
    elif clear_tech_role or tech_product:
        grade, category = GRADE_MATCHED, "matched_tech"
    elif product_role:
        grade, category = GRADE_UNCERTAIN, "generic_product"
    elif operations:
        grade, category = GRADE_UNCERTAIN, "operations_boundary"
    elif partner:
        grade, category = GRADE_UNCERTAIN, "partner_undefined"
    elif role_signal:
        grade, category = GRADE_UNCERTAIN, "insufficient_role_info"
    elif _ROLE_CONTEXT_FREE_REQUEST.search(scope):
        # 纯联系方式/附件请求卡本身不提供岗位方向证据，不能据此默认 matched。
        grade, category = GRADE_UNCERTAIN, "role_context_missing"
    else:
        grade, category = GRADE_MATCHED, "no_role_signal"

    if not has_tech_direction:
        if grade == GRADE_MISMATCH:
            # 没有明确技术方向证据时不能替候选人断言跨领域婉拒，保守转人工。
            grade, category = GRADE_UNCERTAIN, "no_career_direction"
        elif grade == GRADE_MATCHED and (has_language_fact or role_signal):
            # 仅有语言能力或非技术事实，或岗位方向明显但画像无技术方向：不自动 interested。
            grade, category = GRADE_UNCERTAIN, "no_career_direction"

    return RoleFitEvaluation(
        grade=grade,
        category=category,
        has_role_signal=role_signal,
        has_tech_direction=has_tech_direction,
        has_language_fact=has_language_fact,
        below_salary_floor=below_salary_floor,
    )


__all__ = [
    "GRADE_MATCHED", "GRADE_UNCERTAIN", "GRADE_MISMATCH",
    "RoleFitEvaluation", "evaluate_role_fit",
]
