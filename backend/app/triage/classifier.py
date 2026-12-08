"""本地 TF-IDF 意图分类器：余弦相似度、证据不足弃权、可按语料快照重演。

算法与历史版本保持一致，只把“语料从哪来”拆成参数：
- 在线预测使用当前语料（基线样本 + 全部已复核样本，同文以最新复核为准）；
- 重演使用某个语料版本的快照，保证离线席位用各自交付时的样本得到原分数。
"""
from __future__ import annotations

from collections import Counter
from math import log, sqrt
import re

# 出厂基线语料：中心在任何席位上线前就具备的五个主题样本。
BASE_SAMPLES: dict[str, list[str]] = {
    "查询订单": [
        "我的订单到哪里了",
        "帮我查下快递进度",
        "上周买的怎么还没发货",
        "订单编号查不到物流",
    ],
    "投诉建议": [
        "客服态度很差我要投诉",
        "建议增加夜间服务时间",
        "这个功能太难用了",
        "物流太慢严重影响体验",
    ],
    "账户问题": [
        "登录收不到验证码",
        "绑定手机号失败",
        "账户被盗了怎么办",
        "密码重置链接已过期",
    ],
    "退款申请": [
        "我要申请退款",
        "买错东西了怎么退",
        "退款进度在哪里查看",
        "退货地址是什么",
    ],
    "功能咨询": [
        "怎么开通会员",
        "优惠券如何使用",
        "积分怎么兑换",
        "企业认证需要什么材料",
    ],
}

SCORE_CUTOFF = 0.18
MARGIN_CUTOFF = 0.055


def tokens(text: str) -> Counter:
    chunks = re.findall(r"[㐀-鿿]+|[a-z0-9]+", text.lower())
    return Counter(
        token
        for chunk in chunks
        for token in (
            [chunk]
            if chunk.isascii() or len(chunk) == 1
            else [chunk[i : i + 2] for i in range(len(chunk) - 1)]
        )
    )


def baseline_corpus() -> list[tuple[str, str]]:
    """出厂语料，顺序固定，保证版本 0 快照可复现。"""
    return [(sample, label) for label, samples in BASE_SAMPLES.items() for sample in samples]


def classify(text: str, examples: list[tuple[str, str]]) -> tuple[str | None, float, str | None]:
    """按给定语料（文本, 标签）打分，返回（建议标签或 None、最高分、最近邻样本）。"""
    documents = [tokens(sample) for sample, _ in examples]
    frequency = Counter(term for doc in documents for term in doc)

    def vector(counts: Counter) -> dict[str, float]:
        return {
            t: (1 + log(n)) * (1 + log((1 + len(documents)) / (1 + frequency[t])))
            for t, n in counts.items()
        }

    query = vector(tokens(text))
    query_norm = sqrt(sum(v * v for v in query.values()))
    scores: dict[str, tuple[float, str]] = {}
    for (sample, label), doc in zip(examples, documents):
        vec = vector(doc)
        denom = query_norm * sqrt(sum(v * v for v in vec.values()))
        sim = sum(v * vec.get(t, 0) for t, v in query.items()) / denom if denom else 0.0
        if label not in scores or sim > scores[label][0]:
            scores[label] = (sim, sample)
    ranked = sorted(scores, key=lambda label: scores[label][0], reverse=True)
    best = ranked[0]
    score, sample = scores[best]
    runner_up = scores[ranked[1]][0] if len(ranked) > 1 else 0.0
    certain = score >= SCORE_CUTOFF and score - runner_up >= MARGIN_CUTOFF
    return (best if certain else None, round(score, 4), sample if score else None)


def fold_reviews(
    reviews: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """把已复核样本叠到基线语料上；同一文本以最后一次复核为准。

    reviews 必须按记录 id 升序给出，后出现的复核覆盖先前结论，
    这样“并发更正后下一通在线来电沿用新判据”才成立。
    """
    corpus: dict[str, str] = dict(baseline_corpus())
    for text, label in reviews:
        corpus[text] = label
    return list(corpus.items())
