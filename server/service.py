#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
수신 서비스: 회의별 상태를 들고, 백엔드에서 온 회의 알림과 줄 묶음을 요약 코드에 넘긴다.

FastAPI 없이 표준 라이브러리만 쓴다 (server/main.py 가 이 클래스를 HTTP로 감싼다).

흐름
  받기(바로 응답) : 준비 확인 -> 형식 검사 -> 묶음 번호 확인 -> 회의별 대기열에 넣기
  처리(뒤에서)    : 회의마다 일꾼 스레드 하나가 대기열을 순서대로 꺼내 요약 코드에 넘기고,
                   요약이 바뀌면 백엔드로 보낸다 (publisher.py)

묶음 번호 규칙 (입력 형식 문서 7·8장)
  이미 받은 번호      -> 무시 (duplicate)
  다음 번호(마지막+1) -> 받음
  그 밖의 번호        -> 처리하지 않고 BatchOutOfOrder(expected). 백엔드가 expected 번부터 다시 보낸다.
  재시작해서 모르는 회의의 묶음도 같은 길로 처리한다 (expected 는 1).

로그 규칙: 전사 내용은 로그에 남기지 않는다. 회의 번호, 묶음 번호, 개수, 예외 이름만 남긴다.
"""
import json
import logging
import os
import queue
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SUMMARY_DIR = os.path.abspath(os.path.join(HERE, "..", "summary"))
if SUMMARY_DIR not in sys.path:
    sys.path.insert(0, SUMMARY_DIR)

from input_adapter import (adapt_batch, adapt_event, adapt_agendas, adapt_corrections, adapt_summary_edits,  # noqa: E402
                           adapt_item_edits, adapt_decision_edits, adapt_status_edits, adapt_offtopic_action, adapt_end_request, AdapterError)
from meeting_live_summary_v2 import LiveSummarizer, Cfg, LIVE_PROMPT_VERSIONS  # noqa: E402
from agenda_classifier import AgendaClassifier, ClassifyCfg  # noqa: E402
from agenda_summarizer import PROMPT_VERSIONS, AgendaSummarizer, SummarizeCfg  # noqa: E402
from agenda_status import AgendaStatusJudge, StatusCfg  # noqa: E402
from agenda_items import ITEM_PROMPT_VERSIONS  # noqa: E402
from agenda_opinions import AgendaOpinions, OpinionCfg  # noqa: E402
from agenda_todos import AgendaTodos, TodoCfg  # noqa: E402
from agenda_offtopic import AgendaOffTopic, OffTopicCfg  # noqa: E402
from call_limit import LIMITER as CALL_LIMITER  # noqa: E402
from agenda_leftover import AgendaLeftover  # noqa: E402
from transcript_terms import TranscriptTerms, TermsFeed, Glossary, TermsCfg  # noqa: E402
from .publisher import AGENDA_CLASSIFICATION, AGENDA_BOARD, TRANSCRIPT_TERMS  # noqa: E402

log = logging.getLogger("ai-service")

SUPPORTED_PROVIDERS = ("echo", "gemini", "anthropic", "openai")   # bedrock 은 다음 작업에서 추가
PROVIDER_KEYS = {                                                 # provider 별로 필요한 API 키 환경변수 (하나만 있으면 됨)
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}


class ConfigError(ValueError):
    """환경변수 설정이 잘못됐을 때."""


class BatchOutOfOrder(Exception):
    """묶음 번호가 이어지지 않을 때. expected 번부터 다시 보내야 한다 (HTTP 409)."""

    def __init__(self, expected):
        super().__init__(f"expectedBatch={expected}")
        self.expected = expected


class NotReady(Exception):
    """아직 받을 수 없을 때 (HTTP 503). 백엔드는 보낼 것을 남겨 두고 나중에 다시 보낸다."""


def cfg_from_env(env=None):
    """환경변수 -> 요약기 설정.
    LLM_PROVIDER (기본 echo = 모델을 부르지 않는 테스트용), LLM_MODEL, LLM_FALLBACK_MODEL (선택, 기본 모델 호출이 실패하면 대신 부름),
    WINDOW_SEC, REFRESH_SEC, MAX_CALLS_PER_MEETING, LIVE_SUMMARY_PROMPT (회의 중 주기 요약 프롬프트 버전, 기본 v1)
    """
    env = os.environ if env is None else env
    provider = env.get("LLM_PROVIDER", "echo")
    if provider not in SUPPORTED_PROVIDERS:
        raise ConfigError(f"지원하지 않는 LLM_PROVIDER: {provider} (가능: {', '.join(SUPPORTED_PROVIDERS)})")
    fb_provider = env.get("LLM_FALLBACK_PROVIDER")      # 폴백 모델은 summary/meeting_summary.py 의 call_llm 이 환경변수로 직접 읽는다
    if fb_provider and (fb_provider not in SUPPORTED_PROVIDERS or fb_provider == "echo"):
        raise ConfigError(f"지원하지 않는 LLM_FALLBACK_PROVIDER: {fb_provider} (가능: {', '.join(p for p in SUPPORTED_PROVIDERS if p != 'echo')})")
    kw = {"provider": provider, "model": env.get("LLM_MODEL") or None}
    for name, key in (("window_sec", "WINDOW_SEC"), ("refresh_sec", "REFRESH_SEC"), ("max_calls", "MAX_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
    live_prompt = (env.get("LIVE_SUMMARY_PROMPT") or "").strip()      # 회의 중 주기 요약 프롬프트 버전 (기본 v1, v2 는 해요체 + 숫자 표기 그대로)
    if live_prompt:
        if live_prompt not in LIVE_PROMPT_VERSIONS:
            raise ConfigError(f"LIVE_SUMMARY_PROMPT 는 {', '.join(LIVE_PROMPT_VERSIONS)} 중 하나여야 함: {live_prompt}")
        kw["prompt_version"] = live_prompt
    return Cfg(**kw)


def classify_cfg_from_env(env=None, cfg=None):
    """환경변수 -> 안건 분류 설정. 모델은 요약과 같은 LLM_PROVIDER, LLM_MODEL 을 쓴다.
    CLASSIFY_REFRESH_SEC(모델을 부르는 간격, 기본 30초), MAX_CLASSIFY_CALLS_PER_MEETING(회의당 호출 상한, 기본 200)
    """
    env = os.environ if env is None else env
    cfg = cfg or cfg_from_env(env)
    kw = {"provider": cfg.provider, "model": cfg.model}
    for name, key in (("refresh_sec", "CLASSIFY_REFRESH_SEC"), ("max_calls", "MAX_CLASSIFY_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
    return ClassifyCfg(**kw)


def summarize_cfg_from_env(env=None, cfg=None):
    """환경변수 -> 안건별 요약 설정. 모델은 요약과 같은 LLM_PROVIDER, LLM_MODEL 을 쓴다.
    AGENDA_SUMMARY_REFRESH_SEC(새 줄이 1개일 때 기다리는 시간, 기본 60초), MAX_AGENDA_SUMMARY_CALLS_PER_MEETING(회의당 호출 상한, 기본 300)
    AGENDA_SUMMARY_PROMPT(안건 요약 프롬프트 버전, 기본 v1. v7 은 해요체와 맥락 교정, v8 은 v7 + 마침표·숫자 표기 그대로. 값이 틀리면 ConfigError)
    AGENDA_UNASSIGNED_SEGMENT_SEC(안건 없이 시작한 회의의 전체 묶음 요약을 나누는 회의 시간 구간, 기본 300초. 0 이면 나누지 않음. 음수면 ConfigError)
    AGENDA_UNASSIGNED_SEGMENT_SENTENCES(전체 묶음 구간마다 문장 수, 기본 1. 1 이상의 정수가 아니면 ConfigError)
    """
    env = os.environ if env is None else env
    cfg = cfg or cfg_from_env(env)
    kw = {"provider": cfg.provider, "model": cfg.model}
    for name, key in (("refresh_sec", "AGENDA_SUMMARY_REFRESH_SEC"), ("max_calls", "MAX_AGENDA_SUMMARY_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
    seg = (env.get("AGENDA_UNASSIGNED_SEGMENT_SEC") or "").strip()
    if seg:
        try:
            kw["unassigned_segment_sec"] = int(seg)
        except ValueError:
            raise ConfigError(f"AGENDA_UNASSIGNED_SEGMENT_SEC 는 0 이상의 정수여야 함: {seg}")
        if kw["unassigned_segment_sec"] < 0:
            raise ConfigError(f"AGENDA_UNASSIGNED_SEGMENT_SEC 는 0 이상의 정수여야 함: {seg}")
    seg_n = (env.get("AGENDA_UNASSIGNED_SEGMENT_SENTENCES") or "").strip()
    if seg_n:
        try:
            kw["unassigned_segment_sentences"] = int(seg_n)
        except ValueError:
            raise ConfigError(f"AGENDA_UNASSIGNED_SEGMENT_SENTENCES 는 1 이상의 정수여야 함: {seg_n}")
        if kw["unassigned_segment_sentences"] < 1:
            raise ConfigError(f"AGENDA_UNASSIGNED_SEGMENT_SENTENCES 는 1 이상의 정수여야 함: {seg_n}")
    prompt = (env.get("AGENDA_SUMMARY_PROMPT") or "").strip()
    if prompt:
        if prompt not in PROMPT_VERSIONS:
            raise ConfigError(f"AGENDA_SUMMARY_PROMPT 는 {', '.join(PROMPT_VERSIONS)} 중 하나여야 함: {prompt}")
        kw["prompt_version"] = prompt
    return SummarizeCfg(**kw)


def status_cfg_from_env(env=None, cfg=None):
    """환경변수 -> 안건 상태 판정 설정. 모델은 요약과 같은 LLM_PROVIDER, LLM_MODEL 을 쓴다.
    AGENDA_STATUS_REFRESH_SEC(새 줄이 1개일 때 기다리는 시간, 기본 60초), MAX_AGENDA_STATUS_CALLS_PER_MEETING(회의당 호출 상한, 기본 300),
    AGENDA_STATUS_RECHECK_DECIDED(0 또는 1, 기본 1: AI가 낸 결정이 잠긴 안건은 새 줄이 1개여도 바로 다시 판정한다. 0이면 예전처럼 기다린다)
    """
    env = os.environ if env is None else env
    cfg = cfg or cfg_from_env(env)
    kw = {"provider": cfg.provider, "model": cfg.model}
    for name, key in (("refresh_sec", "AGENDA_STATUS_REFRESH_SEC"), ("max_calls", "MAX_AGENDA_STATUS_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
    recheck = (env.get("AGENDA_STATUS_RECHECK_DECIDED") or "").strip()
    if recheck:
        if recheck not in ("0", "1"):
            raise ConfigError(f"AGENDA_STATUS_RECHECK_DECIDED 는 0 또는 1 이어야 함: {recheck}")
        kw["recheck_decided"] = recheck == "1"
    return StatusCfg(**kw)


def _item_prompt_from_env(env, key):
    """의견·할 일 프롬프트 버전 환경변수. 안 넣거나 비우면 기본(v1)이고, 허용값이 아니면 시작할 때 설정 오류다."""
    v = (env.get(key) or "").strip()
    if not v:
        return {}
    if v not in ITEM_PROMPT_VERSIONS:
        raise ConfigError(f"{key} 는 {', '.join(ITEM_PROMPT_VERSIONS)} 중 하나여야 함: {v}")
    return {"prompt_version": v}


def opinion_cfg_from_env(env=None, cfg=None):
    """환경변수 -> 안건 의견 정리 설정. 모델은 요약과 같은 LLM_PROVIDER, LLM_MODEL 을 쓴다.
    AGENDA_OPINION_REFRESH_SEC(새 줄이 1개일 때 기다리는 시간, 기본 60초), AGENDA_OPINION_MIN_LINES(호출을 시작하는 안건 줄 수, 기본 4),
    MAX_AGENDA_OPINION_CALLS_PER_MEETING(회의당 호출 상한, 기본 300),
    AGENDA_OPINION_PROMPT(의견 프롬프트 버전, 기본 v1. v2 는 받아쓰기 오류 맥락 교정 + 숫자 표기 그대로, v3 는 사실·현황도 근거로 담고
    풀린 우려·답이 나온 질문을 우려·질문으로 두지 않음. 값이 틀리면 ConfigError)
    """
    env = os.environ if env is None else env
    cfg = cfg or cfg_from_env(env)
    kw = {"provider": cfg.provider, "model": cfg.model}
    for name, key in (("refresh_sec", "AGENDA_OPINION_REFRESH_SEC"), ("min_lines", "AGENDA_OPINION_MIN_LINES"),
                      ("max_calls", "MAX_AGENDA_OPINION_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
    kw.update(_item_prompt_from_env(env, "AGENDA_OPINION_PROMPT"))
    return OpinionCfg(**kw)


def todo_cfg_from_env(env=None, cfg=None):
    """환경변수 -> 안건 할 일 추출 설정. 모델은 요약과 같은 LLM_PROVIDER, LLM_MODEL 을 쓴다.
    AGENDA_TODO_REFRESH_SEC(새 줄이 1개일 때 기다리는 시간, 기본 60초), MAX_AGENDA_TODO_CALLS_PER_MEETING(회의당 호출 상한, 기본 300),
    AGENDA_TODO_PROMPT(할 일 프롬프트 버전, 기본 v1. v2 는 받아쓰기 오류 맥락 교정 + 숫자 표기 그대로, v3 는 일하는 방식에 대한 말과
    이미 해 둔 일을 빼고 문장에 설명을 섞지 않음. 값이 틀리면 ConfigError)
    """
    env = os.environ if env is None else env
    cfg = cfg or cfg_from_env(env)
    kw = {"provider": cfg.provider, "model": cfg.model}
    for name, key in (("refresh_sec", "AGENDA_TODO_REFRESH_SEC"), ("max_calls", "MAX_AGENDA_TODO_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
    kw.update(_item_prompt_from_env(env, "AGENDA_TODO_PROMPT"))
    return TodoCfg(**kw)


def terms_from_env(env=None, cfg=None):
    """환경변수 -> 전사 속 용어 설정. 반환: (TermsCfg, Glossary). 꺼져 있으면 (None, None).
    TRANSCRIPT_TERMS(0 또는 1, 기본 0 = 끔. 끄면 용어 목록을 보내지 않고 모델도 부르지 않는다),
    TRANSCRIPT_TERMS_GLOSSARY_PATH(팀 용어집 JSON 경로, 없으면 모델 길만), TRANSCRIPT_TERMS_REFRESH_SEC(새 줄이 모자랄 때 기다리는 시간, 기본 60초),
    MAX_TRANSCRIPT_TERMS_CALLS_PER_MEETING(회의당 모델 호출 상한, 기본 400). 모델은 요약과 같은 LLM_PROVIDER, LLM_MODEL 을 쓴다.
    값이 틀리거나 용어집을 읽지 못하면 ConfigError (서버가 뜨지 않는다)."""
    env = os.environ if env is None else env
    cfg = cfg or cfg_from_env(env)
    raw = (env.get("TRANSCRIPT_TERMS") or "0").strip()
    if raw not in ("0", "1"):
        raise ConfigError(f"TRANSCRIPT_TERMS 는 0 이나 1 이어야 함: {raw}")
    if raw == "0":
        return None, None
    kw = {"provider": cfg.provider, "model": cfg.model}
    for name, key in (("refresh_sec", "TRANSCRIPT_TERMS_REFRESH_SEC"), ("max_calls", "MAX_TRANSCRIPT_TERMS_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
    path = (env.get("TRANSCRIPT_TERMS_GLOSSARY_PATH") or "").strip()
    if path and not os.path.exists(path):
        raise ConfigError("TRANSCRIPT_TERMS_GLOSSARY_PATH 의 파일이 없음")        # 경로가 틀린 것을 조용히 빈 용어집으로 넘기지 않는다
    try:
        glossary = Glossary.load(path)
    except ValueError as e:
        raise ConfigError(f"용어집 오류: {e}")
    return TermsCfg(**kw), glossary


def offtopic_cfg_from_env(env=None, cfg=None):
    """환경변수 -> 주제 변경 감지 설정. 모델은 요약과 같은 LLM_PROVIDER, LLM_MODEL 을 쓴다 (새 안건 제목을 만들 때만 부른다).
    AGENDA_OFFTOPIC_SEC(해당 없음이 이만큼 이어지면 새 안건 제안, 기본 60초), AGENDA_OFFTOPIC_LONG_SEC(제안을 무시한 뒤 이만큼 더 이어지면
    "지금 다른 이야기" 알림, 기본 180초), MAX_AGENDA_OFFTOPIC_CALLS_PER_MEETING(회의당 제목 호출 상한, 기본 20)
    """
    env = os.environ if env is None else env
    cfg = cfg or cfg_from_env(env)
    kw = {"provider": cfg.provider, "model": cfg.model}
    for name, key in (("threshold_sec", "AGENDA_OFFTOPIC_SEC"), ("long_sec", "AGENDA_OFFTOPIC_LONG_SEC"),
                      ("max_calls", "MAX_AGENDA_OFFTOPIC_CALLS_PER_MEETING")):
        if env.get(key):
            try:
                kw[name] = int(env[key])
            except ValueError:
                raise ConfigError(f"{key} 는 정수여야 함: {env[key]}")
            if kw[name] <= 0:
                raise ConfigError(f"{key} 는 1 이상이어야 함: {env[key]}")
    return OffTopicCfg(**kw)


def parallel_from_env(env=None):
    """환경변수 AGENDA_PARALLEL -> 안건 단계(상태, 안건 요약, 의견, 할 일, 주제 변경)를 동시에 돌릴지. 기본 0(차례로).
    분류를 마친 직후의 이 단계들은 서로의 결과를 읽지 않고 분류기 상태만 읽으므로 동시에 불러도 결과는 같다. 모델 호출 시간이 겹쳐 묶음당 처리 시간이 줄어든다."""
    env = os.environ if env is None else env
    v = (env.get("AGENDA_PARALLEL") or "0").strip()
    if v not in ("0", "1"):
        raise ConfigError(f"AGENDA_PARALLEL 은 0 또는 1 이어야 함: {v}")
    return v == "1"


COALESCE_MAX_LIMIT = 10


def coalesce_from_env(env=None):
    """환경변수 BATCH_COALESCE_MAX -> 대기열에 밀린 줄 묶음을 한 번에 처리할 최대 개수. 기본 1(하나씩, 지금처럼).
    처리가 도착 속도를 못 따라가 묶음이 쌓였을 때만 효과가 있다. 쌓인 묶음의 줄을 모두 넣은 뒤 분류와 안건 단계를 한 번만 돈다."""
    env = os.environ if env is None else env
    v = (env.get("BATCH_COALESCE_MAX") or "1").strip()
    try:
        n = int(v)
    except ValueError:
        raise ConfigError(f"BATCH_COALESCE_MAX 는 1~{COALESCE_MAX_LIMIT} 의 정수여야 함: {v}")
    if not 1 <= n <= COALESCE_MAX_LIMIT:
        raise ConfigError(f"BATCH_COALESCE_MAX 는 1~{COALESCE_MAX_LIMIT} 의 정수여야 함: {v}")
    return n


IDLE_FLUSH_MAX_SEC = 600


def idle_flush_from_env(env=None):
    """환경변수 AGENDA_IDLE_FLUSH_SEC -> 조용할 때 안건 쪽 대기를 건너뛰고 한 번 처리하기까지의 초. 기본 0(꺼짐, 예전 동작).
    켜면 (1) 줄 묶음이 이 시간 동안 안 오고 대기 중인 줄이 있을 때, (2) pause 알림을 받았을 때, 분류·상태·요약의 대기를 건너뛰고 한 번 처리한다.
    시계는 실제 시간이다(음성 시간이 아니라). 같은 상태에서는 한 번만 하고, 새 일감이 오면 다시 할 수 있다."""
    env = os.environ if env is None else env
    v = (env.get("AGENDA_IDLE_FLUSH_SEC") or "").strip()
    if not v:
        return 0
    try:
        n = int(v)
    except ValueError:
        raise ConfigError(f"AGENDA_IDLE_FLUSH_SEC 는 0~{IDLE_FLUSH_MAX_SEC} 의 정수여야 함: {v}")
    if not 0 <= n <= IDLE_FLUSH_MAX_SEC:
        raise ConfigError(f"AGENDA_IDLE_FLUSH_SEC 는 0~{IDLE_FLUSH_MAX_SEC} 의 정수여야 함: {v}")
    return n


WORKER_REST_MAX_SEC = 86400


def worker_rest_from_env(env=None):
    """환경변수 MEETING_WORKER_REST_SEC -> 회의에 일감이 이만큼(초) 없으면 일꾼 스레드를 쉬게 한다. 기본 0(꺼짐, 예전 동작).
    end 없이 조용해진 회의의 스레드가 서버를 다시 띄울 때까지 남지 않게 한다. 회의 상태는 지우지 않으므로 다음 일감이 오면 일꾼을 다시 띄워 이어서 처리한다.
    상태까지 지우지 않는 이유: 오래 쉰 회의에 줄 없이 end 만 오면 줄을 다시 받을 기회가 없어 빈 결과가 마지막 값으로 나간다."""
    env = os.environ if env is None else env
    v = (env.get("MEETING_WORKER_REST_SEC") or "").strip()
    if not v:
        return 0
    try:
        n = int(v)
    except ValueError:
        raise ConfigError(f"MEETING_WORKER_REST_SEC 는 0~{WORKER_REST_MAX_SEC} 의 정수여야 함: {v}")
    if not 0 <= n <= WORKER_REST_MAX_SEC:
        raise ConfigError(f"MEETING_WORKER_REST_SEC 는 0~{WORKER_REST_MAX_SEC} 의 정수여야 함: {v}")
    return n


CALL_LIMIT_MAX = 1000


def call_limit_from_env(env=None):
    """환경변수 -> 회의 진행 중 모델 호출의 전체 동시 수 상한 (limit, 기다리는 최대 시간 초, 경고 대기 시간 초). summary/call_limit.py 참고.
      LLM_MAX_CONCURRENT     0(기본)이면 상한 없음(예전 동작). 1 이상이면 서버 전체에서 동시에 나가는 호출이 이 수를 넘지 않는다
      LLM_QUEUE_TIMEOUT_SEC  상한 때문에 기다리는 최대 시간. 0(기본)이면 끝까지 기다린다
      LLM_QUEUE_WARN_SEC     이만큼 이상 기다린 호출은 경고 로그 (기본 10)"""
    env = os.environ if env is None else env

    def number(key, default, cast, low, high):
        v = (env.get(key) or "").strip()
        if not v:
            return default
        try:
            n = cast(v)
        except ValueError:
            raise ConfigError(f"{key} 는 {low} 이상 {high} 이하의 숫자여야 함: {v}")
        if not low <= n <= high:
            raise ConfigError(f"{key} 는 {low} 이상 {high} 이하의 숫자여야 함: {v}")
        return n

    limit = number("LLM_MAX_CONCURRENT", 0, int, 0, CALL_LIMIT_MAX)
    queue_timeout = number("LLM_QUEUE_TIMEOUT_SEC", 0.0, float, 0.0, 3600.0)
    warn = number("LLM_QUEUE_WARN_SEC", 10.0, float, 0.0, 3600.0)
    return limit, queue_timeout, warn


DEFAULT_RETAIN_SEC = 3600
EVICTED_MAX = 10000                  # 정리한 회의 번호를 기억하는 최대 개수


def retain_from_env(env=None):
    """환경변수 MEETING_RETAIN_SEC -> 끝난 회의의 상태를 메모리에 남겨 두는 시간(초). 기본 3600(1시간). 0이면 정리하지 않는다(예전 동작).
    끝난 회의는 이 시간이 지나면 상태와 일꾼 스레드를 정리한다. 정리 뒤에 같은 회의로 뭔가 오면 끝난 회의로 보고 무시한다."""
    env = os.environ if env is None else env
    v = (env.get("MEETING_RETAIN_SEC") or "").strip()
    if not v:
        return DEFAULT_RETAIN_SEC
    try:
        n = int(v)
    except ValueError:
        raise ConfigError(f"MEETING_RETAIN_SEC 는 0 이상의 정수여야 함: {v}")
    if n < 0:
        raise ConfigError(f"MEETING_RETAIN_SEC 는 0 이상의 정수여야 함: {v}")
    return n


class EndedMeeting:
    """정리한 회의 대신 돌려주는 자리표시. 끝난 회의로만 응답하고 상태는 갖지 않는다 (같은 회의가 되살아나지 않게)."""
    status = "ended"
    evicted = True

    def __init__(self, meeting_id):
        self.meeting_id = meeting_id
        self.lock = threading.Lock()


class MeetingState:
    def __init__(self, meeting_id, cfg, llm=None, classify_cfg=None, classify_llm=None, summarize_cfg=None, summarize_llm=None,
                 status_cfg=None, status_llm=None, opinion_cfg=None, opinion_llm=None, todo_cfg=None, todo_llm=None,
                 offtopic_cfg=None, offtopic_llm=None, terms_cfg=None, terms_llm=None, terms_glossary=None):
        self.meeting_id = meeting_id
        self.id_raw = meeting_id            # 백엔드가 보낸 meetingId 의 원래 값(숫자일 수 있음). 돌려보내는 본문에 쓴다
        self.summarizer = LiveSummarizer(meeting_id, cfg, llm=llm, verbose=False)
        self.classifier = AgendaClassifier(meeting_id, classify_cfg, llm=classify_llm)
        self.agenda_summarizer = AgendaSummarizer(self.classifier, summarize_cfg, llm=summarize_llm)   # 분류 결과를 읽어 안건별로 요약
        self.status_judge = AgendaStatusJudge(self.classifier, status_cfg, llm=status_llm)   # 분류 결과를 읽어 안건 상태를 판정
        self.opinions = AgendaOpinions(self.classifier, opinion_cfg or OpinionCfg(provider=cfg.provider, model=cfg.model),
                                       llm=opinion_llm)                  # 분류 결과를 읽어 안건별 의견을 정리
        self.todos = AgendaTodos(self.classifier, todo_cfg or TodoCfg(provider=cfg.provider, model=cfg.model),
                                 llm=todo_llm)                           # 분류 결과를 읽어 안건별 할 일을 뽑음 (참석자 명단은 안건 목록과 함께 받는다)
        self.offtopic = AgendaOffTopic(self.classifier, offtopic_cfg or OffTopicCfg(provider=cfg.provider, model=cfg.model),
                                       llm=offtopic_llm)                 # 분류 결과를 읽어 해당 없음이 오래 이어지면 새 안건을 제안
        self.leftover = AgendaLeftover()    # 종료 버튼을 누르면 미결 안건 목록을 만든다 (모델을 부르지 않는다)
        # 전사 속 용어. TRANSCRIPT_TERMS=1 일 때만 (기본 꺼짐). 안건 쪽과 따로 줄 저장소·대기열·일꾼을 둔다(안건 처리가 밀려도 기다리지 않게)
        self.terms_feed = TermsFeed(meeting_id, self.classifier) if terms_cfg is not None else None
        self.terms = (TranscriptTerms(self.terms_feed, terms_glossary, terms_cfg, llm=terms_llm)
                      if terms_cfg is not None else None)
        self.terms_queue = queue.Queue()
        self.terms_worker = None
        self.terms_sig = None               # 마지막으로 보낸 용어 목록 (같으면 다시 보내지 않는다)
        self.terms_version = 0              # 마지막으로 보낸 용어 목록의 version
        self.cls_version = 0                # 백엔드로 보낸 안건 분류 결과의 마지막 version
        self.status = "new"                 # new -> running <-> paused -> ended
        self.ended_at = None                # 종료 처리를 마친 시각 (Registry 의 시계). 이 시각에서 retain_sec 이 지나면 정리한다
        self.lock = threading.Lock()
        self.queue = queue.Queue()
        self.worker = None
        self.max_batch = 0                  # 지금까지 받은 마지막 묶음 번호 (1부터 빠짐없이 이어진다)
        self.out_of_order = 0               # 번호가 이어지지 않아 다시 보내 달라고 한 횟수
        self.seen_events = set()            # (event, atMs)
        self.events = []                    # [{"event", "atMs"}]
        self.warnings = 0
        self.counts = {"batches": 0, "lines": 0, "edits": 0}
        self.errors = 0
        self.err_lock = threading.Lock()     # 단계를 동시에 돌릴 때 errors 를 안전하게 올린다
        self.version = 0                    # 백엔드로 보낸 요약의 마지막 version
        self.last_sig = None                # 마지막으로 보낸 요약의 내용 (같으면 다시 보내지 않음)
        self.idle_done = False              # 지금 상태에서 조용한 때 처리를 이미 했나 (새 일감이 오면 다시 False)
        self.idle_flushes = 0               # 조용하거나 일시정지라 대기를 건너뛴 횟수 (상태 조회용)
        self.worker_rests = 0               # 일감이 없어 일꾼이 쉬러 간 횟수 (상태 조회용)


class Registry:
    def __init__(self, cfg, llm=None, publisher=None, env=None, classify_cfg=None, classify_llm=None,
                 summarize_cfg=None, summarize_llm=None, status_cfg=None, status_llm=None,
                 opinion_cfg=None, opinion_llm=None, todo_cfg=None, todo_llm=None, offtopic_cfg=None, offtopic_llm=None,
                 parallel=None, coalesce_max=None, terms_cfg=None, terms_llm=None, terms_glossary=None,
                 retain_sec=None, clock=None, call_limit=None, idle_flush_sec=None, worker_rest_sec=None):
        self.cfg = cfg
        self.llm = llm                      # 시험용: 모델 호출 대신 쓸 함수
        self.publisher = publisher
        self.env = os.environ if env is None else env
        self.classify_cfg = classify_cfg or classify_cfg_from_env(self.env, cfg)
        self.classify_llm = classify_llm    # 시험용: 안건 분류에서 모델 호출 대신 쓸 함수
        self.summarize_cfg = summarize_cfg or summarize_cfg_from_env(self.env, cfg)
        self.summarize_llm = summarize_llm  # 시험용: 안건별 요약에서 모델 호출 대신 쓸 함수
        self.status_cfg = status_cfg or status_cfg_from_env(self.env, cfg)
        self.status_llm = status_llm        # 시험용: 안건 상태 판정에서 모델 호출 대신 쓸 함수
        self.opinion_cfg = opinion_cfg or opinion_cfg_from_env(self.env, cfg)
        self.opinion_llm = opinion_llm      # 시험용: 안건 의견 정리에서 모델 호출 대신 쓸 함수
        self.todo_cfg = todo_cfg or todo_cfg_from_env(self.env, cfg)
        self.todo_llm = todo_llm            # 시험용: 안건 할 일 추출에서 모델 호출 대신 쓸 함수
        self.offtopic_cfg = offtopic_cfg or offtopic_cfg_from_env(self.env, cfg)
        self.offtopic_llm = offtopic_llm    # 시험용: 새 안건 제목 만들기에서 모델 호출 대신 쓸 함수
        if terms_cfg is not None:           # 시험용: 직접 넣으면 켠 것으로 본다
            self.terms_cfg, self.terms_glossary = terms_cfg, terms_glossary or Glossary([])
        else:
            self.terms_cfg, self.terms_glossary = terms_from_env(self.env, cfg)    # 꺼져 있으면 (None, None)
        self.terms_llm = terms_llm          # 시험용: 용어 후보 찾기에서 모델 호출 대신 쓸 함수
        self.parallel = parallel_from_env(self.env) if parallel is None else bool(parallel)   # 안건 단계를 동시에 돌릴지
        self.coalesce_max = coalesce_from_env(self.env) if coalesce_max is None else int(coalesce_max)   # 밀린 묶음을 한 번에 처리할 최대 개수
        self.call_limit = call_limit_from_env(self.env) if call_limit is None else tuple(call_limit)   # 모델 호출 전체 동시 수 상한
        CALL_LIMITER.configure(*self.call_limit)
        if self.call_limit[0]:
            log.info("모델 호출 전체 동시 수 상한 %d (기다리는 최대 %s초, 경고 %s초)", self.call_limit[0],
                     self.call_limit[1] or "제한 없음", self.call_limit[2])
        self.shutting_down = False
        self.meetings = {}
        self.retain_sec = retain_from_env(self.env) if retain_sec is None else int(retain_sec)   # 끝난 회의를 남겨 두는 시간 (0 이면 정리 안 함)
        self.clock = clock or time.monotonic
        self.idle_flush_sec = idle_flush_from_env(self.env) if idle_flush_sec is None else idle_flush_sec   # 조용하거나 일시정지면 이 초 뒤 대기를 건너뛴다 (0 이면 끔)
        self.worker_rest_sec = worker_rest_from_env(self.env) if worker_rest_sec is None else worker_rest_sec   # 일감이 이 초 동안 없으면 일꾼을 쉬게 한다 (0 이면 끔)
        self.evicted = {}                   # 정리한 회의 번호 -> 정리한 시각. 번호만 남긴다 (상한 EVICTED_MAX 개)
        self.lock = threading.Lock()

    # ---------------- 준비 상태 ----------------
    def ready(self):
        """(준비됨, 이유). 종료 중이거나 필요한 API 키가 없으면 준비되지 않은 것으로 본다."""
        if self.shutting_down:
            return False, "서버 종료 중"
        keys = PROVIDER_KEYS.get(self.cfg.provider)
        if keys and self.llm is None and not any(self.env.get(k) for k in keys):
            return False, f"{self.cfg.provider} API 키가 설정되지 않음 ({' 또는 '.join(keys)})"
        return True, None

    def _require_ready(self):
        ok, why = self.ready()
        if not ok:
            raise NotReady(why)

    # ---------------- 받기 ----------------
    def _sweep(self):
        """끝난 지 retain_sec 이 지난 회의를 정리한다. 락 안에서 부른다. 받는 요청마다 한 번 훑는다 (따로 타이머를 두지 않는다)."""
        if not self.retain_sec or not self.meetings:
            return
        now = self.clock()
        for mid in [k for k, v in self.meetings.items() if v.ended_at is not None and now - v.ended_at >= self.retain_sec]:
            del self.meetings[mid]
            self.evicted[mid] = now
            log.info("끝난 회의 상태를 정리함 meeting=%s", mid)
        while len(self.evicted) > EVICTED_MAX:
            self.evicted.pop(next(iter(self.evicted)))      # 가장 오래된 번호부터 잊는다

    def _get(self, meeting_id, raw_id=None):
        with self.lock:
            self._sweep()
            if meeting_id in self.evicted:
                return EndedMeeting(meeting_id)
            m = self.meetings.get(meeting_id)
            if m is None:
                m = self.meetings[meeting_id] = MeetingState(meeting_id, self.cfg, self.llm, self.classify_cfg, self.classify_llm,
                                                             self.summarize_cfg, self.summarize_llm,
                                                             self.status_cfg, self.status_llm,
                                                             self.opinion_cfg, self.opinion_llm, self.todo_cfg, self.todo_llm,
                                                             self.offtopic_cfg, self.offtopic_llm,
                                                             self.terms_cfg, self.terms_llm, self.terms_glossary)
                if raw_id is not None:
                    m.id_raw = raw_id
            return m

    @staticmethod
    def _check_same_id(path_id, body_id):
        if path_id != body_id:
            raise AdapterError(f"meetingId가 주소와 다름 (주소 {path_id}, 본문 {body_id})")

    def receive_batch(self, path_meeting_id, msg):
        self._require_ready()
        a = adapt_batch(msg)                                   # 형식이 틀리면 AdapterError
        self._check_same_id(path_meeting_id, a["meeting_id"])
        m = self._get(a["meeting_id"], a.get("meeting_id_raw"))
        n = a["seq"]
        with m.lock:
            if m.status == "ended":
                log.warning("종료된 회의의 묶음 무시 meeting=%s batch=%s", m.meeting_id, n)
                return {"accepted": False, "result": "ignored", "reason": "ended", "batch": n}
            if n <= m.max_batch:
                log.info("중복 묶음 무시 meeting=%s batch=%s", m.meeting_id, n)
                return {"accepted": True, "result": "duplicate", "batch": n}
            if n != m.max_batch + 1:
                m.out_of_order += 1
                log.warning("묶음 번호가 이어지지 않음 meeting=%s 받은 번호=%s 기대 번호=%s", m.meeting_id, n, m.max_batch + 1)
                raise BatchOutOfOrder(m.max_batch + 1)
            m.max_batch = n
            if m.status == "new":
                m.status = "running"
            m.counts["batches"] += 1
            m.counts["lines"] += len(a["lines"])
            m.counts["edits"] += len(a["edits"])
            a["sent_ms"] = max((l["end_ms"] for l in a["lines"]), default=0)
            m.queue.put(("batch", a))
            self._ensure_worker(m)
            if m.terms is not None:                              # 용어는 안건 쪽 대기열과 따로 바로 처리한다
                m.terms_queue.put(("batch", a))
                self._ensure_terms_worker(m)
            log.info("묶음 수신 meeting=%s batch=%s lines=%s edits=%s", m.meeting_id, n, len(a["lines"]), len(a["edits"]))
        return {"accepted": True, "result": "accepted", "batch": n}

    def receive_event(self, path_meeting_id, msg):
        self._require_ready()
        ev = adapt_event(msg)
        self._check_same_id(path_meeting_id, ev["meeting_id"])
        m = self._get(ev["meeting_id"], ev.get("meeting_id_raw"))
        name, at_ms = ev["event"], ev["at_ms"]
        if getattr(m, "evicted", False):                       # 끝나고 정리한 회의: 상태를 되살리지 않는다
            return {"accepted": False, "result": "ignored", "reason": "ended", "event": name}
        with m.lock:
            if (name, at_ms) in m.seen_events:
                log.info("중복 알림 무시 meeting=%s event=%s", m.meeting_id, name)
                return {"accepted": True, "result": "duplicate", "event": name}
            warning = self._transition_warning(m, name)
            m.seen_events.add((name, at_ms))
            m.events.append({"event": name, "atMs": at_ms})
            if name in ("start", "resume"):
                m.status = "running"
            elif name == "pause":
                m.status = "paused"
                if self.idle_flush_sec:                          # 일시정지하면 기다리던 줄을 바로 처리한다 (다음 줄이 안 온다)
                    m.queue.put(("idle", None))
                    self._ensure_worker(m)
            elif name == "end":
                m.status = "ended"
                m.queue.put(("end", ev))
                self._ensure_worker(m)
                if m.terms is not None:
                    m.terms_queue.put(("end", ev))
                    self._ensure_terms_worker(m)
            if warning:
                m.warnings += 1
                log.warning("알림 순서가 이상함 meeting=%s event=%s: %s", m.meeting_id, name, warning)
            log.info("알림 수신 meeting=%s event=%s atMs=%s", m.meeting_id, name, at_ms)
        out = {"accepted": True, "result": "accepted", "event": name}
        if warning:
            out["warning"] = warning
        return out

    def receive_agendas(self, path_meeting_id, msg):
        """안건 목록 전체 (agenda-contract.md 4장). 받으면 바로 응답하고 분류는 뒤에서 한다."""
        self._require_ready()
        a = adapt_agendas(msg)
        self._check_same_id(path_meeting_id, a["meeting_id"])
        m = self._get(a["meeting_id"], a.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        result = m.classifier.set_agendas(a["version"], a["agendas"])
        log.info("안건 목록 수신 meeting=%s version=%s agendas=%s result=%s", m.meeting_id, a["version"], len(a["agendas"]), result)
        if result == "stale":
            return {"accepted": True, "result": "stale"}        # 명단도 같은 version 으로 거르므로 함께 무시한다
        if a["attendees"] is not None:                          # 선택 필드. 없으면 이전 명단을 그대로 둔다
            m.todos.set_roster(a["attendees"])
        self._put(m, ("tick", None))  # 모아 둔 줄을 분류하고, 안건 삭제로 바뀐 줄을 내보낸다
        return {"accepted": True, "result": "accepted", "version": a["version"]}

    def receive_corrections(self, path_meeting_id, msg):
        """사람이 고친 분류 (agenda-contract.md 7장)."""
        self._require_ready()
        c = adapt_corrections(msg)
        self._check_same_id(path_meeting_id, c["meeting_id"])
        m = self._get(c["meeting_id"], c.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        applied = m.classifier.apply_corrections(c["corrections"])
        log.info("고친 분류 수신 meeting=%s corrections=%s applied=%s", m.meeting_id, len(c["corrections"]), applied)
        if applied:
            self._put(m, ("tick", None))
        return {"accepted": True, "result": "accepted" if applied else "stale", "applied": applied}

    def receive_summary_edits(self, path_meeting_id, msg):
        """사람이 고친 요약 문장 (agenda-summary-contract.md 5장)."""
        self._require_ready()
        e = adapt_summary_edits(msg)
        self._check_same_id(path_meeting_id, e["meeting_id"])
        m = self._get(e["meeting_id"], e.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        r = m.agenda_summarizer.apply_edits(e["edits"])
        if r["applied"]:
            self._put(m, ("tick", None))  # 고친 안건은 기다리지 않고 다음 주기에 다시 요약한다
        return {"accepted": True, "result": "accepted" if r["applied"] else "stale", "applied": r["applied"], "ignored": r["ignored"]}

    def receive_decision_edits(self, path_meeting_id, msg):
        """사람이 고친 결정 내용 (agenda-status-contract.md 7장). 고친 사항은 고정하고 상태만 계속 판정한다."""
        self._require_ready()
        e = adapt_decision_edits(msg)
        self._check_same_id(path_meeting_id, e["meeting_id"])
        m = self._get(e["meeting_id"], e.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        r = m.status_judge.apply_edits(e["edits"])
        if r["applied"]:
            self._put(m, ("tick", None))  # 고친 안건은 기다리지 않고 다음 주기에 다시 판정한다
        return {"accepted": True, "result": "accepted" if r["applied"] else "stale", "applied": r["applied"], "ignored": r["ignored"]}

    def receive_status_edits(self, path_meeting_id, msg):
        """사용자가 정한 결정할 사항의 상태 (agenda-status-contract.md 7.5). 사용자가 정한 상태는 AI가 바꾸지 않고, AUTO 는 AI 판정으로 돌아간다."""
        self._require_ready()
        e = adapt_status_edits(msg)
        self._check_same_id(path_meeting_id, e["meeting_id"])
        m = self._get(e["meeting_id"], e.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        r = m.status_judge.apply_status_edits(e["edits"])
        if r["applied"]:
            self._put(m, ("tick", None))  # 바뀐 안건은 기다리지 않고 다음 주기에 바로 보드에 반영한다
        return {"accepted": True, "result": "accepted" if r["applied"] else "stale", "applied": r["applied"], "ignored": r["ignored"]}

    def receive_item_edits(self, path_meeting_id, msg):
        """사람이 고친 의견·할 일 (agenda-opinions-contract.md 5장)."""
        self._require_ready()
        e = adapt_item_edits(msg)
        self._check_same_id(path_meeting_id, e["meeting_id"])
        m = self._get(e["meeting_id"], e.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        applied, ignored = 0, []
        for extractor in (m.opinions, m.todos):
            mine = [x for x in e["edits"] if x["target"] == extractor.TARGET]
            if mine:
                r = extractor.apply_edits(mine)
                applied += r["applied"]
                ignored += r["ignored"]
        if applied:
            self._put(m, ("tick", None))  # 고친 안건은 기다리지 않고 다음 주기에 다시 처리한다
        return {"accepted": True, "result": "accepted" if applied else "stale", "applied": applied, "ignored": ignored}

    def receive_offtopic_action(self, path_meeting_id, msg):
        """새 안건 제안·"지금 다른 이야기" 알림을 무시했다는 알림 (agenda-offtopic-contract.md 5장)."""
        self._require_ready()
        a = adapt_offtopic_action(msg)
        self._check_same_id(path_meeting_id, a["meeting_id"])
        m = self._get(a["meeting_id"], a.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        r = m.offtopic.dismiss(a["rev"], at_ms=a["at_ms"])
        if r == "applied":
            self._put(m, ("tick", None))  # 다음 주기에 제안을 거두는 보드를 보낸다
        return {"accepted": True, "result": {"applied": "accepted", "stale": "stale", "not_active": "not_active"}[r], "applied": r == "applied"}

    def receive_end_request(self, path_meeting_id, msg):
        """종료 버튼 요청·이어서 논의하기 (agenda-leftover-contract.md 4장). 목록은 다음 안건 보드의 leftover 칸으로 나간다."""
        self._require_ready()
        a = adapt_end_request(msg)
        self._check_same_id(path_meeting_id, a["meeting_id"])
        m = self._get(a["meeting_id"], a.get("meeting_id_raw"))
        with m.lock:
            if m.status == "ended":
                return {"accepted": False, "result": "ignored", "reason": "ended"}
        r = m.leftover.request(a["action"], a["rev"])
        if r == "applied":
            self._put(m, ("flush", None))  # 앞서 받은 줄을 모두 처리한 뒤, 대기를 건너뛰고 한 번 더 돌려 보드를 보낸다
        return {"accepted": True, "result": {"applied": "accepted", "stale": "stale", "not_active": "not_active"}[r], "applied": r == "applied"}

    @staticmethod
    def _transition_warning(m, name):
        started = any(e["event"] == "start" for e in m.events)
        if name == "start" and started:
            return "start가 이미 있음"
        if name == "pause" and m.status != "running":
            return f"진행 중이 아닌데 pause (현재 {m.status})"
        if name == "resume" and m.status != "paused":
            return f"멈춘 상태가 아닌데 resume (현재 {m.status})"
        return None

    # ---------------- 뒤에서 처리 ----------------
    def _put(self, m, item):
        """일감을 넣고 일꾼을 깨운다. 일꾼은 같은 락 안에서 '대기열이 비었나'를 보고 쉬러 가므로, 락 없이 넣으면 일감이 남은 채 일꾼이 사라질 수 있다."""
        with m.lock:
            m.queue.put(item)
            self._ensure_worker(m)

    def _ensure_worker(self, m):
        """일꾼이 없으면 띄운다. m.lock 안에서 부른다."""
        if m.worker is None or not m.worker.is_alive():
            m.worker = threading.Thread(target=self._run, args=(m,), name=f"meeting-{m.meeting_id}", daemon=True)
            m.worker.start()

    def _run(self, m):
        carry = None                                             # 묶음을 모으다 만난 다른 일감(종료, 틱 등). 다음 차례에 먼저 처리한다
        waits = [s for s in (self.idle_flush_sec, self.worker_rest_sec) if s]
        quiet_from = time.monotonic()                            # 마지막 일감을 마친 때 (실제 시간)
        while True:
            if carry is not None:
                kind, payload = carry
            else:
                try:
                    kind, payload = m.queue.get(timeout=min(waits, default=None))   # 둘 다 0(꺼짐)이면 기다리기만 한다
                except queue.Empty:
                    quiet = time.monotonic() - quiet_from
                    # 조용함: 대기 중인 줄이 있으면 한 번 처리할 일감을 넣는다. 그때까지는 쉬러 가지 않는다
                    if self.idle_flush_sec and not m.idle_done and m.status in ("running", "paused") and self._waiting(m):
                        if quiet >= self.idle_flush_sec:
                            m.queue.put(("idle", None))
                        continue
                    if self.worker_rest_sec and quiet >= self.worker_rest_sec and self._rest(m, "worker", m.queue):
                        return
                    continue
            carry = None
            batches = [payload] if kind == "batch" else []
            # 대기열에 줄 묶음이 밀려 있으면 최대 coalesce_max 개까지 모아 한 번에 처리한다. 순서는 지키므로 다른 일감을 만나면 거기서 멈춘다
            while kind == "batch" and len(batches) < self.coalesce_max:
                try:
                    kind2, payload2 = m.queue.get_nowait()
                except queue.Empty:
                    break
                if kind2 == "batch":
                    batches.append(payload2)
                else:
                    carry = (kind2, payload2)
                    break
            try:
                # 요약과 안건 분류는 서로 실패해도 영향을 주지 않는다
                if kind == "batch":
                    if len(batches) > 1:
                        log.info("밀린 묶음을 합쳐서 처리 meeting=%s batches=%s", m.meeting_id, len(batches))

                    def live():
                        first = self._each(m.summarizer.receive, batches)   # 한 묶음이 실패해도 나머지 묶음은 넣는다
                        self._maybe_publish(m, final=False)
                        if first:
                            raise first

                    def classify_and_steps():
                        self._step(m, "classify", lambda: self._classify(m, batches=batches))
                        self._agenda_steps(m)
                    self._with_live(m, "batch", live, classify_and_steps)
                elif kind == "end":
                    def finish_summary():
                        m.summarizer.now_ms = max(m.summarizer.now_ms, payload["at_ms"])
                        m.summarizer.finish()
                        self._maybe_publish(m, final=True)

                    def classify_and_steps():
                        self._step(m, "classify", lambda: self._classify(m, end_ms=payload["at_ms"], final=True))
                        self._agenda_steps(m, final=True)
                    self._with_live(m, "end", finish_summary, classify_and_steps)
                elif kind == "idle":
                    m.idle_done = True                           # 같은 상태에서 되풀이하지 않는다 (모델이 실패해도 새 줄이 올 때까지 다시 하지 않는다)
                    if self._waiting(m):
                        m.idle_flushes += 1
                        log.info("조용하거나 일시정지라 대기를 건너뛰고 처리 meeting=%s", m.meeting_id)
                        self._step(m, "classify", lambda: self._classify(m, flush=True))
                        self._agenda_steps(m, flush=True)
                elif kind in ("tick", "flush"):
                    flush = m.leftover.take_flush() if kind == "flush" else False   # 종료 버튼: 대기를 건너뛰고 한 번 돌린다 (AI-07)
                    self._step(m, "classify", lambda: self._classify(m, flush=flush))
                    self._agenda_steps(m, flush=flush)
            finally:
                if kind != "idle":
                    m.idle_done = False                          # 새 일감을 처리했다
                quiet_from = time.monotonic()
                for _ in range(len(batches) if kind == "batch" else 1):
                    m.queue.task_done()                              # 가져온 일감 수만큼 (다음으로 넘긴 carry 는 그때 센다)
            if kind == "end":
                m.ended_at = self.clock()                            # 종료 처리를 마친 때부터 정리 시간을 센다
                with m.lock:
                    if carry is None and m.queue.empty():
                        m.worker = None                              # 끝난 회의의 일꾼은 쉬러 간다 (뒤늦게 일감이 오면 _ensure_worker 가 다시 띄운다)
                        return

    @staticmethod
    def _rest(m, attr, q):
        """대기열이 비어 있으면 일꾼 자리(attr)를 비우고 True. 일감을 넣는 쪽과 같은 락이라 그 사이에 온 일감을 놓치지 않는다."""
        with m.lock:
            if not q.empty():
                return False
            setattr(m, attr, None)
            m.worker_rests += 1
        log.info("일감이 없어 일꾼이 쉼 meeting=%s worker=%s", m.meeting_id, attr)
        return True

    @staticmethod
    def _waiting(m):
        """안건 쪽에서 기다리는 줄이 있는가: 아직 분류하지 않은 줄(분류기), 새 줄 1개라 미룬 상태 판정·안건 요약."""
        c = m.classifier
        with c.lock:
            if c.pending and c.agendas and not c.halted:
                return True
        for part in (m.status_judge, m.agenda_summarizer):
            with part.lock:
                if any(st.get("wait_since") is not None for st in part.ag.values()):
                    return True
        return False

    @staticmethod
    def _each(fn, items):
        """items 마다 fn 을 부른다. 하나가 실패해도 나머지는 계속 넣고, 처음 난 예외를 돌려준다(없으면 None)."""
        first = None
        for item in items:
            try:
                fn(item)
            except Exception as e:  # noqa: BLE001
                first = first or e
        return first

    def _with_live(self, m, name, live_fn, rest_fn):
        """회의 중 요약(live_fn)과 안건 쪽 처리(rest_fn: 분류 -> 안건 단계 -> 보드)를 하나씩 처리한다.
        self.parallel 이면 둘을 동시에 돌리고 둘 다 끝나야 다음 묶음으로 간다. 회의 중 요약은 분류기와 안건 단계를 읽지 않고
        자기 상태만 쓰며, 백엔드로 보내는 길(publisher.submit)은 락으로 지킨다."""
        if not self.parallel:
            self._step(m, name, live_fn)
            rest_fn()
            return
        t = threading.Thread(target=self._step, args=(m, name, live_fn), name=f"meeting-{m.meeting_id}-live", daemon=True)
        t.start()
        try:
            rest_fn()
        finally:
            t.join()

    @staticmethod
    def _step(m, name, fn):
        try:
            fn()
        except Exception as e:                                  # 한 건이 실패해도 일꾼은 계속 돈다
            with m.err_lock:
                m.errors += 1
            log.error("처리 실패 meeting=%s kind=%s error=%s", m.meeting_id, name, type(e).__name__)

    def _classify(self, m, batch=None, end_ms=None, final=False, flush=False, batches=None):
        """줄 묶음을 분류기에 넘기고, 분류할 때가 되었으면 분류한 뒤 바뀐 것을 백엔드로 보낸다. flush 이면 기다리지 않고 분류한다.
        batches: 밀린 묶음 여러 개를 순서대로 넣고 분류는 한 번만 한다."""
        items = list(batches) if batches is not None else ([batch] if batch is not None else [])
        first = self._each(m.classifier.receive, items)
        if end_ms is not None:
            m.classifier.advance(end_ms)
        m.classifier.process(final=final or flush)
        self._publish_classification(m, final)
        if first:
            raise first

    def _publish_classification(self, m, final):
        if self.publisher is None or not self.publisher.enabled:
            return
        r = m.classifier.take_result(final=final)
        if r is None:
            return
        m.cls_version = max(m.cls_version + 1, int(time.time() * 1000))     # 재시작해도 줄어들지 않도록 시각(밀리초) 이상으로
        payload = {"schemaVersion": r["schemaVersion"], "meetingId": m.id_raw, "version": m.cls_version,
                   **{k: v for k, v in r.items() if k not in ("schemaVersion", "meetingId")}}
        self.publisher.submit(m.meeting_id, payload, kind=AGENDA_CLASSIFICATION)

    def _agenda_steps(self, m, final=False, flush=False):
        """분류를 마친 직후 같은 흐름에서 상태 판정 -> 안건 요약 -> 의견 -> 할 일 -> 주제 변경 -> 미결 안건 -> 보드 전송 순서로 돈다.
        단계마다 따로 가둬서, 한 단계가 실패하거나 멈춰도 다른 단계와 보드 전송은 계속된다.
        flush: 종료 버튼을 눌렀을 때. 상태 판정과 안건 요약은 새 줄이 1개일 때 기다리는 규칙을 건너뛴다(종료 확정은 아니다). 의견·할 일은 이월하지 않아 건너뛰지 않는다.
        self.parallel 이면 앞의 다섯 단계(상태 ~ 주제 변경)를 동시에 돌리고 모두 끝난 뒤에 미결 안건과 보드 전송을 한다(회의 중 요약은 _with_live 가 분류와 함께 돌린다).
        다섯 단계는 서로의 결과를 읽지 않고 분류기 상태만 복사해 읽으므로(각자 _view) 순서가 바뀌어도 결과는 같다."""
        steps = [("agenda_status", lambda: m.status_judge.process(final=final, flush=flush)),
                 ("agenda_summary", lambda: m.agenda_summarizer.process(final=final or flush)),
                 ("agenda_opinions", lambda: m.opinions.process(final=final)),
                 ("agenda_todos", lambda: m.todos.process(final=final)),
                 ("agenda_offtopic", lambda: m.offtopic.process(final=final))]
        if self.parallel:
            threads = [threading.Thread(target=self._step, args=(m, name, fn), name=f"meeting-{m.meeting_id}-{name}", daemon=True)
                       for name, fn in steps]
            for t in threads:
                t.start()
            for t in threads:
                t.join()                                         # 보드는 모든 단계가 끝난 뒤에 한 번만 만든다
        else:
            for name, fn in steps:
                self._step(m, name, fn)
        self._step(m, "agenda_leftover", lambda: m.leftover.process(final=final))
        self._step(m, "agenda_board", lambda: self._publish_board(m))

    @staticmethod
    def _safe(m, name, fn):
        """보드에 담을 값을 읽다가 실패해도 보드 전송은 계속한다 (그 칸은 빈 배열로 보낸다)."""
        try:
            return fn()
        except Exception as e:
            with m.err_lock:
                m.errors += 1
            log.error("보드 값 읽기 실패 meeting=%s kind=%s error=%s", m.meeting_id, name, type(e).__name__)
            return None

    @staticmethod
    def _leftover_meta(m):
        """보드의 leftover 칸 재료. 종료 버튼이 눌리지 않았고 회의도 끝나지 않았으면 None. 목록의 상태는 종료 확정을 가정한 값이다."""
        st = m.leftover.state()
        if st is None:
            return None
        return {**st, "status_info": m.status_judge.board_status(preview_final=True)}

    def _publish_board(self, m):
        """바뀐 안건 보드 전체 상태(요약, 상태, 의견, 할 일, 주제 변경 제안, 미결 안건 목록, 오늘 회의 요약 정리본)를 백엔드로 보낸다."""
        if self.publisher is None or not self.publisher.enabled:
            return
        opinions = self._safe(m, "opinions", m.opinions.board_items)
        todos = self._safe(m, "todos", m.todos.board_items)
        off_topic = self._safe(m, "offtopic", m.offtopic.board)
        leftover = self._safe(m, "leftover", lambda: self._leftover_meta(m))     # 읽지 못하면 칸을 비운다(null). 보드 전송은 계속한다
        board = m.agenda_summarizer.take_board(status_info=m.status_judge.board_status(), opinions=opinions, todos=todos,
                                               based_extra=max(m.opinions.based_on_seq(), m.todos.based_on_seq()), off_topic=off_topic,
                                               leftover=leftover)
        if board is not None:
            self.publisher.submit(m.meeting_id, board, kind=AGENDA_BOARD)

    # ---------------- 전사 속 용어 (안건 쪽과 따로 도는 일꾼) ----------------
    def _ensure_terms_worker(self, m):
        if m.terms_worker is None or not m.terms_worker.is_alive():
            m.terms_worker = threading.Thread(target=self._run_terms, args=(m,), name=f"meeting-{m.meeting_id}-terms", daemon=True)
            m.terms_worker.start()

    def _run_terms(self, m):
        """용어 전용 일꾼. 안건 분류·안건 단계와 대기열이 따로라서, 그쪽 모델 호출이나 밀린 묶음을 기다리지 않는다.
        밀린 줄 묶음은 모두 넣은 뒤 한 번에 처리한다. 순서: 용어집 길(모델 없음) -> 보내기 -> 모델 길 -> 보내기.
        회의 끝(end)을 만나면 마지막 줄까지 용어집 길로만 보고 final 로 한 번 보낸 뒤 쉬러 간다 (쉬지 않으면 회의를 정리해도 스레드와 상태가 남는다)."""
        while True:
            try:
                items = [m.terms_queue.get(timeout=self.worker_rest_sec or None)]   # 0(꺼짐)이면 기다리기만 한다
            except queue.Empty:
                if self._rest(m, "terms_worker", m.terms_queue):
                    return
                continue
            while items[-1][0] == "batch":
                try:
                    items.append(m.terms_queue.get_nowait())
                except queue.Empty:
                    break
            try:
                batches = [p for k, p in items if k == "batch"]
                end = next((p for k, p in items if k == "end"), None)
                if batches:
                    self._step(m, "transcript_terms_receive", lambda: self._raise_first(self._each(m.terms_feed.receive, batches)))
                    self._step(m, "transcript_terms_fast", lambda: self._terms_fast(m))
                if end is not None:
                    m.terms_feed.advance(end["at_ms"])
                    self._step(m, "transcript_terms", lambda: m.terms.process(final=True))
                    self._step(m, "transcript_terms_publish", lambda: self._publish_terms(m, True))
                elif batches:
                    self._step(m, "transcript_terms", lambda: self._terms_rounds(m))
                    self._step(m, "transcript_terms_publish", lambda: self._publish_terms(m, False))
            finally:
                for _ in items:
                    m.terms_queue.task_done()
            if end is not None:
                with m.lock:
                    if m.terms_queue.empty():
                        m.terms_worker = None                    # 뒤늦게 일감이 오면 _ensure_terms_worker 가 다시 띄운다
                        return

    @staticmethod
    def _raise_first(err):
        """_each 가 돌려준 첫 실패를 다시 올린다 (한 묶음이 실패해도 나머지는 넣고, 실패는 오류로 센다)."""
        if err:
            raise err

    @staticmethod
    def _terms_rounds(m):
        """모델 길을 돌린다. 밀린 줄이 한 번에 주는 줄 수보다 많으면 남은 줄이 기준에 모자랄 때까지 이어서 부른다."""
        while m.terms.process():
            pass

    def _terms_fast(self, m):
        """용어집 길만 돌고(모델 없음), 새 용어가 있으면 바로 보낸다. 모델 길 응답을 기다리지 않게 하려는 것이다."""
        if m.terms.scan_glossary():
            self._publish_terms(m, False)

    def _publish_terms(self, m, final):
        """이 회의에서 찾은 전사 속 용어 목록을 안건과 상관없이 보낸다 (transcript-terms-contract.md).
        목록이 바뀌었을 때만 보내고, 회의가 끝나면(final) 바뀌지 않았어도 final=true 로 한 번 보낸다. 아무것도 찾지 않았으면 끝날 때만 보낸다."""
        if self.publisher is None or not self.publisher.enabled:
            return
        terms = m.terms.terms()
        sig = json.dumps(terms, ensure_ascii=False, sort_keys=True)
        if not final and (sig == m.terms_sig or (not terms and m.terms_sig is None)):
            return
        m.terms_sig = sig
        m.terms_version = max(m.terms_version + 1, int(time.time() * 1000))   # 재시작해도 줄어들지 않도록 시각(밀리초) 이상으로
        self.publisher.submit(m.meeting_id, {"meetingId": m.id_raw, "version": m.terms_version, "final": bool(final), "terms": terms},
                              kind=TRANSCRIPT_TERMS)

    def _maybe_publish(self, m, final):
        """요약이 바뀌었으면(또는 종료이면) 백엔드로 보낼 목록에 올린다."""
        if self.publisher is None or not self.publisher.enabled:
            return
        summary = m.summarizer.export_summary()["summary"]
        sig = json.dumps(summary, ensure_ascii=False, sort_keys=True)
        if not final and (sig == m.last_sig or (not summary and m.last_sig is None)):
            return
        m.last_sig = sig
        m.version = max(m.version + 1, int(time.time() * 1000))   # 재시작해도 줄어들지 않도록 시각(밀리초) 이상으로
        self.publisher.submit(m.meeting_id, {
            "schemaVersion": "0.1",
            "meetingId": m.id_raw,
            "version": m.version,
            "atMs": m.summarizer.now_ms,
            "final": final,
            "summary": summary,
        })

    def wait_idle(self, meeting_id, timeout=10.0):
        """시험용: 대기열이 빌 때까지 기다린다."""
        m = self.meetings.get(meeting_id)
        if m is None:
            return True
        done = threading.Event()

        def waiter():
            m.queue.join()
            m.terms_queue.join()
            done.set()
        threading.Thread(target=waiter, daemon=True).start()
        return done.wait(timeout)

    # ---------------- 상태 (전사 내용은 넣지 않는다) ----------------
    def status(self, meeting_id):
        m = self.meetings.get(meeting_id)
        if m is None:
            return None
        with m.lock:
            return {
                "meetingId": m.meeting_id,
                "status": m.status,
                "lastBatch": m.max_batch,
                "received": dict(m.counts),
                "outOfOrder": m.out_of_order,
                "events": list(m.events),
                "warnings": m.warnings,
                "errors": m.errors,
                "queued": m.queue.qsize(),
                "idleFlushes": m.idle_flushes,
                "workerRests": m.worker_rests,
                "llmCalls": m.summarizer.calls,
                "provider": self.cfg.provider,
                "summaryVersion": m.version,
                "duplicateSeq": m.classifier.store.conflicts,
                "agendaClassification": {**m.classifier.info(), "version": m.cls_version},
                "agendaSummary": m.agenda_summarizer.info(),
                "agendaStatus": m.status_judge.info(),
                "agendaOpinions": m.opinions.info(),
                "agendaTodos": m.todos.info(),
                "agendaOffTopic": m.offtopic.info(),
                "transcriptTerms": m.terms.info() if m.terms is not None else None,
                "agendaLeftover": m.leftover.info(),
                "agendaTodaySummary": m.agenda_summarizer.today_info(),
                "publisher": self.publisher.info() if self.publisher else {"enabled": False},
            }
