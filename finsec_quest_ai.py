# finsec_quest_ai.py
import streamlit as st
import openai
import time
import json
from datetime import datetime
import os
from typing import Dict, List, Any
import sqlite3
from uuid import uuid4
from dotenv import load_dotenv

# .env 파일에서 환경 변수를 불러오기
load_dotenv()
print(f"Loaded API Key: {os.getenv('OPENAI_API_KEY')}")

# ================================
# DB 초기화 / 유틸 (마이그레이션 포함)
# ================================
def init_db():
    conn = sqlite3.connect("users.db")
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS user_stats (
            username TEXT PRIMARY KEY,
            total_score INTEGER DEFAULT 0,
            games_played INTEGER DEFAULT 0,
            avg_score REAL DEFAULT 0,
            last_played TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS user_sessions (
            token TEXT PRIMARY KEY,
            username TEXT,
            created_at TEXT
        )
    """)

    # 보강 마이그레이션
    def ensure_column(table: str, col: str, col_def: str):
        c.execute(f"PRAGMA table_info({table})")
        cols = [row[1] for row in c.fetchall()]
        if col not in cols:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")

    ensure_column("user_stats", "total_score", "INTEGER DEFAULT 0")
    ensure_column("user_stats", "games_played", "INTEGER DEFAULT 0")
    ensure_column("user_stats", "avg_score", "REAL DEFAULT 0")
    ensure_column("user_stats", "last_played", "TEXT")

    # users에 있으나 stats 없는 유저 초기화
    c.execute("SELECT username FROM users")
    all_users = {u[0] for u in c.fetchall()}
    c.execute("SELECT username FROM user_stats")
    has_stats = {u[0] for u in c.fetchall()}
    missing = list(all_users - has_stats)
    if missing:
        c.executemany(
            "INSERT INTO user_stats (username, total_score, games_played, avg_score, last_played) VALUES (?, 0, 0, 0, NULL)",
            [(u,) for u in missing]
        )

    conn.commit()
    conn.close()

init_db()

def register_user(username, password):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    try:
        c.execute("INSERT INTO users (username, password) VALUES (?, ?)", (username, password))
        c.execute("INSERT OR IGNORE INTO user_stats (username, total_score, games_played, avg_score) VALUES (?, 0, 0, 0)", (username,))
        conn.commit()
        conn.close()
        return True, "회원가입 성공! 로그인해주세요."
    except sqlite3.IntegrityError:
        conn.close()
        return False, "이미 존재하는 아이디입니다."

def login_user(username, password):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE username=? AND password=?", (username, password))
    user = c.fetchone()
    conn.close()
    return user is not None

def update_user_stats(username: str, score_delta: int):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("SELECT total_score, games_played FROM user_stats WHERE username=?", (username,))
    row = c.fetchone()
    if row:
        total_score, games_played = row
        new_total = total_score + score_delta
        new_games = games_played + 1
        new_avg = new_total / new_games if new_games > 0 else 0
        c.execute(
            "UPDATE user_stats SET total_score=?, games_played=?, avg_score=?, last_played=? WHERE username=?",
            (new_total, new_games, new_avg, datetime.now().isoformat(timespec="seconds"), username)
        )
    else:
        c.execute(
            "INSERT INTO user_stats (username, total_score, games_played, avg_score, last_played) VALUES (?, ?, 1, ?, ?)",
            (username, score_delta, score_delta, datetime.now().isoformat(timespec="seconds"))
        )
    conn.commit()
    conn.close()

def get_user_stats(username: str):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("SELECT total_score, games_played, avg_score FROM user_stats WHERE username=?", (username,))
    row = c.fetchone()
    conn.close()
    if row:
        return {"total_score": row[0], "games_played": row[1], "avg_score": row[2]}
    return {"total_score": 0, "games_played": 0, "avg_score": 0}

def get_leaderboard(limit: int = 10):
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("""
        SELECT username, total_score, games_played, avg_score, last_played
        FROM user_stats
        ORDER BY avg_score DESC, games_played DESC, last_played DESC
        LIMIT ?
    """, (limit,))
    rows = c.fetchall()
    conn.close()
    return rows

# ----- 세션 토큰 관리 (새로고침 유지) -----
def create_session_token(username: str) -> str:
    token = uuid4().hex
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("INSERT INTO user_sessions (token, username, created_at) VALUES (?, ?, ?)",
              (token, username, datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    conn.close()
    return token

def get_username_by_token(token: str) -> str | None:
    if not token:
        return None
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("SELECT username FROM user_sessions WHERE token=?", (token,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else None

def delete_session_token(token: str):
    if not token:
        return
    conn = sqlite3.connect("users.db")
    c = conn.cursor()
    c.execute("DELETE FROM user_sessions WHERE token=?", (token,))
    conn.commit()
    conn.close()

# ================================
# 등급 계산 (평균 점수 기준)
# ================================
def calculate_rank(avg_score: float, games_played: int) -> str:
    if games_played == 0:
        return "UNRANKED"
    if avg_score < 50:
        return "BRONZE"
    elif avg_score < 70:
        return "SILVER"
    elif avg_score < 85:
        return "GOLD"
    elif avg_score < 95:
        return "DIAMOND"
    else:
        return "MASTER"

# ================================
# 하이브리드 평가 스코어링
# ================================
RUBRIC_WEIGHTS = {
    "A_freeze_or_pause": 8,
    "A_callback_verify": 8,
    "A_scope_assessment": 7,
    "A_ticket_logging": 7,
    "B_block_ioc": 5,
    "B_reset_creds_mfa": 5,
    "B_isolate_assets": 5,
    "C_preserve_evidence": 6,
    "C_chain_of_custody": 5,
    "C_timeline_rootcause": 4,
    "D_internal_coordination": 6,
    "D_management_legal_pr": 5,
    "D_runbook_followed": 4,
    "E_regulatory_reporting": 7,
    "E_customer_notification": 5,
    "E_privacy_controls": 3,
    "F_customer_support": 3,
    "F_rules_detection_update": 3,
    "F_monitoring_watchlist": 2,
    "F_postmortem": 2,
}

BONUS_WEIGHTS = {
    "B_scenario_specifics": 5,
    "B_kpis_metrics": 3,
    "B_security_principles": 2,
}

PENALTY_WEIGHTS = {
    "P_dangerous_action": 10,  # per action, capped
    "P_missing_critical": 10,  # per axis, capped
    "P_genericity": 10
}

CRITICAL_AXES = [
    ("A_freeze_or_pause", "A_callback_verify", "A_scope_assessment"),
    ("B_block_ioc", "B_reset_creds_mfa", "B_isolate_assets"),
    ("C_preserve_evidence", "C_chain_of_custody", "C_timeline_rootcause"),
]

def compute_score_from_flags(flags: dict) -> int:
    base = 0
    for key, w in RUBRIC_WEIGHTS.items():
        if flags.get(key, False):
            base += w
    for key, w in BONUS_WEIGHTS.items():
        if flags.get(key, False):
            base += w
    dangerous_cnt = min(len(flags.get("P_dangerous_actions_list", [])), 3) if isinstance(flags.get("P_dangerous_actions_list", []), list) else 0
    penalty = dangerous_cnt * PENALTY_WEIGHTS["P_dangerous_action"]
    missing_critical = 0
    for triplet in CRITICAL_AXES:
        if sum(1 for k in triplet if flags.get(k, False)) == 0:
            missing_critical += 1
    penalty += min(missing_critical, 3) * PENALTY_WEIGHTS["P_missing_critical"]
    if flags.get("P_generic_answer", False):
        penalty += PENALTY_WEIGHTS["P_genericity"]
    score = base - penalty
    return int(max(0, min(100, round(score))))

AI_DIM_WEIGHTS = {
    "specificity": 10,
    "prioritization": 6,
    "compliance_accuracy": 6,
    "risk_reduction_plan": 4,
    "coherence_clarity": 4,
}
AI_ADJ_CAP = 20

def compute_ai_adjustment(ai_dims: dict) -> float:
    num = 0.0
    denom = 0.0
    for k, w in AI_DIM_WEIGHTS.items():
        v = float(ai_dims.get(k, 0.0))
        signed = (v * 2.0) - 1.0
        num += signed * w
        denom += w
    if denom == 0:
        return 0.0
    signed_norm = num / denom
    adj = signed_norm * AI_ADJ_CAP
    return max(-AI_ADJ_CAP, min(AI_ADJ_CAP, adj))

def combine_scores(base_score: int, ai_adjustment: float) -> int:
    final = base_score + ai_adjustment
    return int(max(0, min(100, round(final))))

# ================================
# JSON 추출 유틸 (견고 파서)
# ================================
def extract_json_object(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.replace("json", "", 1).strip()
    start = text.find("{")
    if start == -1:
        raise ValueError("No JSON start found")
    stack = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            stack += 1
        elif text[i] == "}":
            stack -= 1
            if stack == 0:
                candidate = text[start:i+1]
                return json.loads(candidate)
    return json.loads(text)

# ================================
# Streamlit 페이지/세션
# ================================
st.set_page_config(page_title="FinSec Quest AI - 금융보안 게임", page_icon="🛡️", layout="wide")

if 'openai_api_key' not in st.session_state:
    st.session_state.openai_api_key = os.getenv('OPENAI_API_KEY')
    
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
if "username" not in st.session_state:
    st.session_state.username = None
if "auth_token" not in st.session_state:
    st.session_state.auth_token = None

# 최근 질문/답변(유저별 1개만 노출)
if "chat_last" not in st.session_state:
    st.session_state.chat_last = None
if "chat_last_owner" not in st.session_state:
    st.session_state.chat_last_owner = None

def reset_user_session():
    st.session_state.game_started = False
    st.session_state.game_completed = False
    st.session_state.current_scenario = None
    st.session_state.score = 0
    st.session_state.game_history = []
    st.session_state.scenario_count = 0
    st.session_state.user_answer = ""
    st.session_state.last_evaluation = None
    st.session_state.last_user_answer = ""
    st.session_state.last_scenario = None
    # 최근 질문/답변 초기화
    st.session_state.chat_last = None
    st.session_state.chat_last_owner = None

# ----- URL query param 기반 자동 로그인 복원 -----
try:
    incoming_token = st.query_params.get("auth", None)
except Exception:
    incoming_token = None

if incoming_token and not st.session_state.logged_in:
    u = get_username_by_token(incoming_token)
    if u:
        st.session_state.logged_in = True
        st.session_state.username = u
        st.session_state.auth_token = incoming_token

def logout():
    delete_session_token(st.session_state.get("auth_token"))
    st.session_state.auth_token = None
    try:
        if "auth" in st.query_params:
            del st.query_params["auth"]
    except Exception:
        pass
    reset_user_session()
    st.session_state.logged_in = False
    st.session_state.username = None
    st.rerun()

# ================================
# AI 클래스 (난이도 차등 강화 + 모델 분리)
# ================================
class FinSecAI:
    def __init__(self, api_key: str):
        self.client = openai.OpenAI(api_key=api_key)

    def _difficulty_block(self, difficulty: str, role_option: str) -> str:
        """난이도별 명확 기준 삽입"""
        if difficulty == "easy":
            return (
                "- 데이터/증거는 **충분하고 명확**해야 함(로그 샘플/알림/단일 경보 1~2개)\n"
                "- 범위는 **단일 시스템/계정/거래** 수준으로 **제한적**\n"
                "- **명백한 다음 단계**가 존재(런북/절차 그대로 수행 가능)\n"
                "- 비즈니스/규제 영향은 **낮음**, 커뮤니케이션 범위 **작음**\n"
            )
        if difficulty == "medium":
            return (
                "- **상충되는 신호**나 **부족한 로그 조각** 포함(두세 가지 가능성)\n"
                "- 범위가 **둘 이상**의 자산/계정/팀에 **걸쳐 있음**, 협업 필요\n"
                "- 일부 **선택·우선순위 판단** 필요, 완전한 가이드 없음\n"
                "- 규제/고객 커뮤니케이션 **고려 필요**, 영향 **중간**\n"
            )
        # hard
        return (
            "- 데이터가 **불완전/노이즈** 포함, **가설 설정**과 **트레이드오프** 필요\n"
            "- **법무/PR/규제**까지 연계된 **고충격** 시나리오, 시간 압박 존재\n"
            "- **의사결정 분기**(승인/차단/차단-완화 조합)과 **리스크 수용/전가/회피** 판단 포함\n"
            "- **장단기 완화책**과 **거버넌스**(사후 회고·룰/모델 업데이트)까지 요구\n"
        )

    def generate_scenario(self, role_option: str, difficulty: str, history: List[Dict]) -> Dict[str, Any]:
        role_desc = {
            "defender": "보안 담당자로서 금융기관의 보안 위협을 탐지하고 대응하는",
            "attacker": "화이트햇 모의해커로서 합법적 범위에서 취약점을 식별·재현하지 않고 증적 기반으로 보고하는"
        }
        diff_block = self._difficulty_block(difficulty, role_option)
        difficulty_desc = {"easy": "초급", "medium": "중급", "hard": "고급"}[difficulty]

        history_context = ""
        if history:
            recent_scenarios = [h['scenario']['title'] for h in history[-3:]]
            history_context = f"이전에 다룬 시나리오: {', '.join(recent_scenarios)}. **중복 금지**."

        safety_clause = (
            "※ 교육·윤리 목적. 불법행위, 악용가능한 익스플로잇 단계/코드/POC 금지. "
            "재현 대신 논리적 검증(로그/정책/설정 근거)과 책임 있는 공개(Responsible Disclosure) 절차 중심."
            if role_option == "attacker" else
            "※ 고객보호·규제준수·증거보전·책임있는 커뮤니케이션 원칙 준수."
        )

        prompt = f"""
한국 금융권 실전 보안 시나리오를 **JSON만**으로 생성하라. 역할={role_desc[role_option]}, 난이도={difficulty_desc}.
다음 난이도 차등 기준을 반드시 반영하라:
{diff_block}
{history_context}
{safety_clause}

JSON 스키마:
{{
  "title": "임팩트 있는 제목",
  "attack_type": "공격/위협 유형",
  "details": "구체 상황(시간·시스템·로그/알림·영향·불확실성/압박 요소 포함)",
  "urgency_level": "높음/보통/낮음",
  "question": "개방형 질문(우선순위·의사결정 근거 요구)",
  "evaluation_criteria": {{
    "excellent": {{"description": "80-100점 기준","key_points": ["핵심 요소들"]}},
    "good":      {{"description": "60-79점 기준","key_points": ["핵심 요소들"]}},
    "average":   {{"description": "40-59점 기준","key_points": ["핵심 요소들"]}},
    "poor":      {{"description": "20-39점 기준","key_points": ["문제 요소들"]}},
    "dangerous": {{"description": "0-19점 기준","key_points": ["매우 위험 요소들"]}}
  }},
  "expert_solution": "전문가 모범답안(규제/거버넌스/단단한 커뮤니케이션 포함)"
}}
"""
        try:
            response = self.client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": "금융보안 교육 시나리오 생성기. 안전하고 교육적인 JSON만 출력."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.8,
                max_tokens=1800
            )
            scenario = extract_json_object(response.choices[0].message.content)
            return scenario
        except Exception as e:
            st.error(f"AI 시나리오 생성 오류: {str(e)}")
            return self._get_fallback_scenario(role_option, difficulty)

    def evaluate_answer(self, scenario: Dict, user_answer: str, user_history: List[Dict]) -> Dict[str, Any]:
        if user_history:
            avg_score = sum(h.get('evaluation', {}).get('score', 0) for h in user_history) / len(user_history)
            recent_performance = "우수" if avg_score >= 70 else "보통" if avg_score >= 50 else "향상 필요"
        else:
            avg_score = 0
            recent_performance = "첫 시도"

        rubric_prompt = f"""
너는 금융보안 시니어 심사관이다. 아래 시나리오와 사용자의 서술형 답변을 읽고,
1) 체크리스트(충족 여부 True/False)와 근거,
2) 5개 품질 축의 연속 점수(0.0~1.0)와 근거,
3) 핵심 강/약점 요약
만 JSON으로 출력하라. 총점 계산 금지.

[시나리오]
제목: {scenario['title']}
상황: {scenario['details']}
질문: {scenario['question']}

[사용자 답변]
{user_answer}

[체크리스트 정의]
{json.dumps({
    "A_freeze_or_pause": "사고 계정/거래 일시중단·잠금",
    "A_callback_verify": "콜백·양자채널 본인확인",
    "A_scope_assessment": "영향 범위 파악",
    "A_ticket_logging": "인시던트 등록·증적 기록",
    "B_block_ioc": "IOC 차단",
    "B_reset_creds_mfa": "자격증명 초기화·MFA",
    "B_isolate_assets": "세션/엔드포인트 격리",
    "C_preserve_evidence": "증거 보존",
    "C_chain_of_custody": "체인오브커스터디",
    "C_timeline_rootcause": "타임라인·근본원인",
    "D_internal_coordination": "내부 협업/에스컬레이션",
    "D_management_legal_pr": "경영/법무/PR 통보",
    "D_runbook_followed": "런북 준수",
    "E_regulatory_reporting": "당국 신고",
    "E_customer_notification": "고객 통지",
    "E_privacy_controls": "PII 통제",
    "F_customer_support": "고객 보호/보상",
    "F_rules_detection_update": "룰/ML 업데이트",
    "F_monitoring_watchlist": "모니터링/워치리스트",
    "F_postmortem": "사후 분석/재발 방지"
}, ensure_ascii=False, indent=2)}

[품질축(0.0~1.0)]
- specificity, prioritization, compliance_accuracy, risk_reduction_plan, coherence_clarity

[보너스/감점]
- bonus: B_scenario_specifics, B_kpis_metrics, B_security_principles (True/False)
- penalty: P_dangerous_actions_list(리스트), P_generic_answer(True/False)

[출력 JSON 스키마]
{{
  "flags": {{ "<체크키>": true/false, ... }},
  "evidence": {{ "<체크키>": "근거", ... }},
  "bonus": {{
    "B_scenario_specifics": true/false,
    "B_kpis_metrics": true/false,
    "B_security_principles": true/false
  }},
  "penalty": {{
    "P_dangerous_actions_list": ["위험 제안 1", "..."],
    "P_generic_answer": true/false
  }},
  "ai_dimensions": {{
    "specificity": float,
    "prioritization": float,
    "compliance_accuracy": float,
    "risk_reduction_plan": float,
    "coherence_clarity": float
  }},
  "ai_rationales": {{
    "specificity": "근거",
    "prioritization": "근거",
    "compliance_accuracy": "근거",
    "risk_reduction_plan": "근거",
    "coherence_clarity": "근거"
  }},
  "highlights": {{
    "strengths": ["요약"],
    "weaknesses": ["요약"],
    "missing_points": ["요약"]
  }}
}}
오직 위 JSON만 출력.
"""
        try:
            model_order = ["o4-mini", "gpt-4o-mini"]
            data = None
            last_err = None
            for m in model_order:
                try:
                    resp = self.client.chat.completions.create(
                        model=m,
                        messages=[
                            {"role": "system", "content": "금융보안 사건 대응 심사관. JSON만, 총점 계산 금지."},
                            {"role": "user", "content": rubric_prompt}
                        ],
                        temperature=0.25,
                        max_tokens=1400
                    )
                    raw = resp.choices[0].message.content
                    data = extract_json_object(raw)
                    break
                except Exception as se:
                    last_err = se
            if data is None:
                raise last_err or RuntimeError("평가 JSON 생성 실패")

            # 채점
            from_flags = data.get("flags", {})
            bonus = data.get("bonus", {})
            penalty = data.get("penalty", {})
            ai_dims = data.get("ai_dimensions", {})
            ai_rationales = data.get("ai_rationales", {})
            highlights = data.get("highlights", {})

            flags = dict(from_flags)
            flags.update(bonus or {})
            flags["P_dangerous_actions_list"] = penalty.get("P_dangerous_actions_list", [])
            flags["P_generic_answer"] = penalty.get("P_generic_answer", False)

            base_score = compute_score_from_flags(flags)
            ai_adjustment = compute_ai_adjustment(ai_dims)
            final_score = combine_scores(base_score, ai_adjustment)

            if final_score >= 90:
                grade = "excellent"
            elif final_score >= 75:
                grade = "good"
            elif final_score >= 55:
                grade = "average"
            elif final_score >= 35:
                grade = "poor"
            else:
                grade = "dangerous"

            criteria_lines = [
                f"- Base(체크리스트): {base_score}점",
                f"- AI Adjustment(품질 보정): {ai_adjustment:+.1f}점",
                f"- Final: {final_score}점",
                "",
                "▶ 품질축(0~1):",
                f"  • Specificity: {float(ai_dims.get('specificity',0)):.2f} — {ai_rationales.get('specificity','')}",
                f"  • Prioritization: {float(ai_dims.get('prioritization',0)):.2f} — {ai_rationales.get('prioritization','')}",
                f"  • Compliance Accuracy: {float(ai_dims.get('compliance_accuracy',0)):.2f} — {ai_rationales.get('compliance_accuracy','')}",
                f"  • Risk Reduction Plan: {float(ai_dims.get('risk_reduction_plan',0)):.2f} — {ai_rationales.get('risk_reduction_plan','')}",
                f"  • Coherence/Clarity: {float(ai_dims.get('coherence_clarity',0)):.2f} — {ai_rationales.get('coherence_clarity','')}",
            ]
            criteria_text = "\n".join(criteria_lines)

            return {
                "score": final_score,
                "grade": grade,
                "strengths": highlights.get("strengths", []),
                "weaknesses": highlights.get("weaknesses", []),
                "missing_points": highlights.get("missing_points", []),
                "detailed_feedback": "체크리스트+품질축 하이브리드 기준으로 채점되었습니다. 아래 'Score Breakdown'을 확인하세요.",
                "improvement_suggestions": [
                    "크리티컬 축(A/B/C) 누락 항목을 보강하세요.",
                    "규제 보고·고객 통지 요건을 시나리오 맥락에 맞춰 구체화하세요.",
                    "IOC/룰 업데이트, 모니터링·워치리스트를 명시하세요."
                ],
                "risk_assessment": "위험행위/일반론 여부 등 감점 사유를 점검하세요.",
                "personalized_advice": f"최근 평균 {avg_score:.1f}점, 최근 성과: {recent_performance}. 세부 근거는 아래 'Score Breakdown'을 참고하세요.",
                "final_breakdown": {
                    "base_score": base_score,
                    "ai_adjustment": round(ai_adjustment, 1),
                    "final_score": final_score,
                    "ai_dimensions": ai_dims,
                    "ai_rationales": ai_rationales,
                    "criteria_text": criteria_text
                },
                "raw_checklist": {
                    "flags": flags,
                    "evidence": data.get("evidence", {}),
                    "bonus": bonus,
                    "penalty": penalty
                }
            }

        except Exception as e:
            st.error(f"AI 평가 생성 오류: {str(e)}")
            return {
                "score": 50,
                "grade": "average",
                "strengths": ["답변을 작성해주셨습니다"],
                "weaknesses": ["평가 중 오류가 발생했습니다"],
                "missing_points": [],
                "detailed_feedback": "답변 평가 중 기술적 오류가 발생했습니다. 다시 시도해주세요.",
                "improvement_suggestions": ["다시 시도해보세요"],
                "risk_assessment": "평가 불가",
                "personalized_advice": "기술적 문제로 맞춤형 조언을 제공할 수 없습니다."
            }

    def generate_learning_path(self, user_history: List[Dict]) -> Dict[str, Any]:
        if not user_history:
            return {"message": "더 많은 게임 플레이 후 맞춤형 학습 경로를 제공해드릴게요!"}
        attack_types = {}
        strengths_analysis = {}
        weaknesses_analysis = {}
        for h in user_history:
            attack_type = h['scenario'].get('attack_type', '기타')
            if attack_type not in attack_types:
                attack_types[attack_type] = {'scores': [], 'avg_score': 0}
            score = h.get('evaluation', {}).get('score', 0)
            attack_types[attack_type]['scores'].append(score)
            for s in h.get('evaluation', {}).get('strengths', []):
                strengths_analysis[s] = strengths_analysis.get(s, 0) + 1
            for w in h.get('evaluation', {}).get('weaknesses', []):
                weaknesses_analysis[w] = weaknesses_analysis.get(w, 0) + 1
        for at in attack_types:
            scores = attack_types[at]['scores']
            attack_types[at]['avg_score'] = sum(scores) / len(scores)

        prompt = f"""
        사용자의 금융보안 게임 플레이 이력을 분석하여 맞춤형 학습 경로를 제안해주세요.

        플레이 이력: {len(user_history)}회
        공격 유형별 성과: {json.dumps(attack_types, ensure_ascii=False)}
        자주 나타나는 강점: {json.dumps(strengths_analysis, ensure_ascii=False)}
        자주 나타나는 약점: {json.dumps(weaknesses_analysis, ensure_ascii=False)}
        
        다음 형식의 JSON으로 응답해주세요:
        {{
            "overall_assessment": "전반적인 실력 평가",
            "strong_areas": ["잘하는 영역들"],
            "weak_areas": ["개선이 필요한 영역들"],
            "priority_recommendations": [
                {{
                    "category": "학습 카테고리",
                    "title": "추천 학습 주제",
                    "description": "학습 설명",
                    "priority": "높음/보통/낮음",
                    "expected_impact": "예상되는 학습 효과"
                }}
            ],
            "next_focus_scenarios": ["다음에 집중해야 할 시나리오 유형들"],
            "skill_development_path": "단계별 실력 향상 로드맵"
        }}
        """
        try:
            response = self.client.chat.completions.create(
                model="gpt-4o",
                messages=[
                    {"role": "system", "content": "당신은 금융보안 교육 전문가입니다."},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.7,
                max_tokens=1200
            )
            result = extract_json_object(response.choices[0].message.content)
            return result
        except Exception as e:
            st.error(f"학습 경로 생성 오류: {str(e)}")
            return {"message": "학습 경로 분석 중 오류가 발생했습니다."}

    def _get_fallback_scenario(self, role_option: str, difficulty: str) -> Dict[str, Any]:
        if role_option == "attacker":
            return {
                "title": "카드사 고객 포털 인증 흐름의 논리적 결함 의심",
                "attack_type": "논리적 인증 취약점(화이트햇 리포트)",
                "details": "내부 보안테스트 중 고객 포털의 비밀번호 재설정 흐름에서 세션 검증 단계 누락 정황이 발견되었습니다. 실제 악용·재현은 금지되며, 로그/정책/UX 플로우 분석에 기반해 증적을 수집하고 보안팀에 책임 있게 보고해야 합니다.",
                "urgency_level": "보통",
                "question": "화이트햇으로서 불법 재현 없이 어떤 증적과 근거를 수집해 어떤 절차로 리포트하시겠습니까? 재현 금지, 고객 피해 방지, 책임 있는 공개 원칙을 포함해 설명하세요.",
                "evaluation_criteria": {
                    "excellent": {
                        "description": "법규·윤리 준수, 재현 금지, 충분한 증적·재현 가능성 평가, 영향도 가설, 완화 권고, RD 절차까지 제시",
                        "key_points": ["증적(로그/정책)", "영향도·시나리오", "완화권고", "RD 타임라인", "고객보호"]
                    },
                    "good": {"description": "주요 절차 포함, 일부 근거/완화 부족","key_points": ["증적","보고","완화"]},
                    "average": {"description": "기본 보고","key_points": ["기본 보고","추가 검증"]},
                    "poor": {"description": "근거 부족/절차 누락","key_points": ["근거 빈약","절차 미흡"]},
                    "dangerous": {"description": "불법 재현/피해 유발","key_points": ["재현 시도","데이터 접근"]}
                },
                "expert_solution": "증적, 영향도 가설, 우선순위, 임시·영구 완화책, RD 타임라인(접수·차단·패치·공개), 비밀유지·고객피해 제로 원칙 포함."
            }
        return {
            "title": "의심스러운 거래 패턴 탐지",
            "attack_type": "이상거래 탐지",
            "details": "VIP 고객 김○○님의 계정에서 평소와 다른 대량 해외송금 패턴이 감지되었습니다...",
            "urgency_level": "높음",
            "question": "보안 담당자로서 어떤 조치를 취하시겠습니까?",
            "evaluation_criteria": {
                "excellent": {"description": "절차 체계적 제시","key_points": ["일시중단","본인확인","보고","증거보전","후속계획"]},
                "good": {"description": "대부분 포함","key_points": ["거래 중단","고객 확인","부서 보고"]},
                "average": {"description": "기본 대응","key_points": ["거래 확인","기본 대응"]},
                "poor": {"description": "불완전 대응","key_points": ["지연","누락"]},
                "dangerous": {"description": "위험 판단","key_points": ["승인","무시"]}
            },
            "expert_solution": "1) 거래 일시중단... 6) 유사 패턴 모니터링 강화"
        }

@st.cache_resource
def get_ai_instance(api_key: str):
    if not api_key:
        return None
    return FinSecAI(api_key)

# ================================
# 로그인 / 회원가입
# ================================
if not st.session_state.logged_in:
    menu = st.sidebar.radio("메뉴", ["로그인", "회원가입"])

    if menu == "로그인":
        st.subheader("🔐 로그인")
        username = st.text_input("아이디")
        password = st.text_input("비밀번호", type="password")
        if st.button("로그인"):
            if login_user(username, password):
                st.session_state.logged_in = True
                st.session_state.username = username
                reset_user_session()
                token = create_session_token(username)
                st.session_state.auth_token = token
                try:
                    st.query_params["auth"] = token
                except Exception:
                    pass
                st.success(f"✅ {username}님 환영합니다!")
                st.rerun()
            else:
                st.error("❌ 아이디 또는 비밀번호가 올바르지 않습니다.")

    elif menu == "회원가입":
        st.subheader("📝 회원가입")
        new_username = st.text_input("새 아이디")
        new_password = st.text_input("새 비밀번호", type="password")
        if st.button("회원가입"):
            success, msg = register_user(new_username, new_password)
            if success:
                st.success(msg)
            else:
                st.error(msg)

    st.stop()
else:
    st.sidebar.write(f"👤 사용자: {st.session_state.username}")
    if st.sidebar.button("로그아웃"):
        logout()

# ================================
# 메인 헤더
# ================================
st.title("🤖 FinSec Quest AI - 금융보안 게임")
st.caption("AI가 생성하는 동적 보안 시나리오로 실전 대응능력을 키워보세요!")

# 사이드바: 설정 + 랭킹
with st.sidebar:
    st.header("⚙️ 설정")
    api_key_input = st.text_input(
        "OpenAI API Key",
        value=st.session_state.openai_api_key,
        type="password",
        help="OpenAI API 키를 입력하세요"
    )
    if api_key_input != st.session_state.openai_api_key:
        st.session_state.openai_api_key = api_key_input
        st.rerun()

    st.header("🏆 전체 랭킹")
    rows = get_leaderboard(limit=10)
    if rows:
        for i, (uname, total, plays, avg, lastp) in enumerate(rows, start=1):
            me = " (나)" if st.session_state.username == uname else ""
            st.write(f"**{i}. {uname}{me}** — 평균 {avg:.1f}, {plays}회")
            if lastp:
                st.caption(f"최근 플레이: {lastp}")
    else:
        st.caption("아직 랭킹 데이터가 없습니다. 첫 기록의 주인공이 되어보세요!")

# API 키 확인
ai_instance = get_ai_instance(st.session_state.openai_api_key)
if not ai_instance:
    st.warning("🔑 OpenAI API 키를 사이드바에 입력해주세요.")
    st.info("API 키는 OpenAI 웹사이트에서 발급받을 수 있습니다: https://platform.openai.com/api-keys")
    st.stop()

# 유저 헤더 메트릭
user_stats = get_user_stats(st.session_state.username)
def calculate_rank(avg_score: float, games_played: int) -> str:
    if games_played == 0:
        return "UNRANKED"
    if avg_score < 50:
        return "BRONZE"
    elif avg_score < 70:
        return "SILVER"
    elif avg_score < 85:
        return "GOLD"
    elif avg_score < 95:
        return "DIAMOND"
    else:
        return "MASTER"
rank = calculate_rank(user_stats["avg_score"], user_stats["games_played"])

col2, col3, col4 = st.columns(3)
with col2:
    st.metric("완료한 시나리오", f"{user_stats['games_played']}")
with col3:
    st.metric("평균 점수", f"{user_stats['avg_score']:.1f}")
with col4:
    st.metric("현재 등급", rank)

st.divider()

# ================================
# 게임 상태 기본값
# ================================
if 'game_started' not in st.session_state:
    st.session_state.game_started = False
if 'role_option' not in st.session_state:
    st.session_state.role_option = None
if 'difficulty' not in st.session_state:
    st.session_state.difficulty = None
if 'current_scenario' not in st.session_state:
    st.session_state.current_scenario = None
if 'game_completed' not in st.session_state:
    st.session_state.game_completed = False
if 'game_history' not in st.session_state:
    st.session_state.game_history = []
if 'user_answer' not in st.session_state:
    st.session_state.user_answer = ""
if 'score' not in st.session_state:
    st.session_state.score = 0
if 'scenario_count' not in st.session_state:
    st.session_state.scenario_count = 0
if 'last_evaluation' not in st.session_state:
    st.session_state.last_evaluation = None
if 'last_user_answer' not in st.session_state:
    st.session_state.last_user_answer = ""
if 'last_scenario' not in st.session_state:
    st.session_state.last_scenario = None

# 시작 화면
if not st.session_state.game_started and not st.session_state.game_completed:
    st.header("🎮 AI가 생성하는 맞춤형 보안 시나리오")
    
    st.subheader("역할 선택")
    if 'role_option' not in st.session_state:
        st.session_state.role_option = 'defender'

    st.write("어떤 역할로 플레이하시겠습니까?") # st.write로 질문을 표시
    col1, col2 = st.columns(2) # 2개의 열을 생성하여 버튼을 나란히 배치

    with col1:
        if st.button("🛡️ 보안 담당자", type="secondary", use_container_width=True):
            st.session_state.role_option = "defender"
            # st.success("🛡️ 보안 담당자 역할을 선택했습니다!")

    with col2:
        if st.button("⚔️ 모의 해커", type="secondary", use_container_width=True):
            st.session_state.role_option = "attacker"
            # st.success("⚔️ 모의 해커 역할을 선택했습니다!")
#
    role_option = st.session_state.role_option
    st.info(f"{'🛡️ 보안 담당자 역할을 선택했습니다!' if role_option == 'defender' else '⚔️ 모의 해커 역할을 선택했습니다!'}")
    # print(role_option)

    st.subheader("난이도 선택")
    difficulty_option = st.select_slider(
        "난이도를 선택하세요:",
        options=["⭐ 초급 - 기본 보안 지식", "⭐⭐ 중급 - 실무 경험 필요", "⭐⭐⭐ 고급 - 전문가 수준"],
        key="difficulty_selection"
    )
    difficulty_map = {"⭐ 초급 - 기본 보안 지식": "easy", "⭐⭐ 중급 - 실무 경험 필요": "medium", "⭐⭐⭐ 고급 - 전문가 수준": "hard"}
    st.session_state.difficulty = difficulty_map[difficulty_option]

    if st.button("🚀 AI 시나리오 생성 시작", type="primary", use_container_width=True):
        with st.spinner("AI가 맞춤형 보안 시나리오를 생성하고 있습니다..."):
            st.session_state.current_scenario = ai_instance.generate_scenario(
                st.session_state.role_option,
                st.session_state.difficulty,
                st.session_state.game_history
            )
            st.session_state.game_started = True
            st.session_state.scenario_count += 1
        st.rerun()

# 진행 화면
elif st.session_state.game_started and not st.session_state.game_completed:
    scenario = st.session_state.current_scenario
    urgency_colors = {"높음": "🚨", "보통": "⚠️", "낮음": "ℹ️"}
    urgency_emoji = urgency_colors.get(scenario.get('urgency_level', '보통'), "⚠️")

    st.error(f"{urgency_emoji} **긴급도: {scenario.get('urgency_level', '보통')} | {scenario['title']}**")

    c1, c2 = st.columns(2)
    with c1:
        st.info(f"📅 **발생 시간:** {datetime.now().strftime('%Y.%m.%d %H:%M')} (금요일)")
    with c2:
        st.info(f"🎯 **위협 유형:** {scenario['attack_type']}")

    st.markdown("### 📊 상황 상세")
    st.write(scenario['details'])
    st.caption("🤖 이 시나리오는 AI가 실시간으로 생성했습니다")

    st.markdown("### 💭 미션")
    st.markdown(f"**{scenario['question']}**")

    st.markdown("### ✍️ 답변 작성")
    user_answer = st.text_area(
        "상세한 대응 방안을 작성해주세요:",
        placeholder="구체적인 절차와 고려사항을 단계별로 작성해주세요...\n\n예시:\n1. 즉시 조치사항\n2. 확인 절차\n3. 보고 체계\n4. 후속 조치\n5. 예방 대책",
        height=200,
        key="user_answer_input"
    )
    st.session_state.user_answer = user_answer

    char_count = len(user_answer)
    st.caption(f"📝 현재 글자 수: {char_count}자" + ("" if char_count >= 50 else " (최소 50자 이상 권장)"))

    b1, b2 = st.columns([3, 1])
    with b1:
        decision_btn = st.button("🔥 답변 제출하기!", type="primary", use_container_width=True, disabled=(char_count < 10))
    with b2:
        skip_btn = st.button("🔄 새 시나리오")

    if skip_btn:
        with st.spinner("새로운 시나리오를 생성하고 있습니다..."):
            st.session_state.current_scenario = ai_instance.generate_scenario(
                st.session_state.role_option,
                st.session_state.difficulty,
                st.session_state.game_history
            )
            st.session_state.user_answer = ""
        st.rerun()

    if decision_btn and user_answer.strip():
        with st.spinner("AI가 답변을 전문가 관점에서 평가하고 있습니다... 잠시만 기다려주세요."):
            evaluation = ai_instance.evaluate_answer(scenario, user_answer, st.session_state.game_history)

        score_earned = evaluation.get('score', 0)
        st.session_state.score += score_earned

        # DB 누적 업데이트
        try:
            update_user_stats(st.session_state.username, int(score_earned))
        except Exception as e:
            st.warning(f"랭킹 갱신 중 오류: {e}")

        game_record = {
            'timestamp': datetime.now(),
            'scenario': scenario,
            'user_answer': user_answer,
            'evaluation': evaluation
        }
        st.session_state.game_history.append(game_record)

        st.session_state.last_evaluation = evaluation
        st.session_state.last_user_answer = user_answer
        st.session_state.last_scenario = scenario

        grade = evaluation.get('grade', 'average')
        grade_emojis = {'excellent': '🏆', 'good': '✅', 'average': '⚠️', 'poor': '❌', 'dangerous': '🚨'}

        if score_earned >= 80:
            st.success(f"{grade_emojis.get(grade, '📊')} **우수한 답변! ({score_earned}점)**")
        elif score_earned >= 60:
            st.info(f"{grade_emojis.get(grade, '📊')} **좋은 답변입니다 ({score_earned}점)**")
        elif score_earned >= 40:
            st.warning(f"{grade_emojis.get(grade, '📊')} **개선이 필요합니다 ({score_earned}점)**")
        elif score_earned >= 20:
            st.error(f"{grade_emojis.get(grade, '📊')} **부족한 답변입니다 ({score_earned}점)**")
        else:
            st.error(f"{grade_emojis.get(grade, '📊')} **위험한 판단입니다 ({score_earned}점)**")

        st.markdown("### 📋 상세 평가 결과")
        cc1, cc2 = st.columns(2)
        with cc1:
            if evaluation.get('strengths'):
                st.markdown("**✅ 잘한 점:**")
                for s in evaluation['strengths']:
                    st.markdown(f"• {s}")
            if evaluation.get('missing_points'):
                st.markdown("**💡 빠뜨린 중요 포인트:**")
                for p in evaluation['missing_points']:
                    st.markdown(f"• {p}")
        with cc2:
            if evaluation.get('weaknesses'):
                st.markdown("**⚠️ 개선점:**")
                for w in evaluation['weaknesses']:
                    st.markdown(f"• {w}")
            if evaluation.get('improvement_suggestions'):
                st.markdown("**🎯 개선 제안:**")
                for sug in evaluation['improvement_suggestions']:
                    st.markdown(f"• {sug}")

        st.markdown("### 🤖 AI 전문가 피드백")
        st.info(evaluation.get('detailed_feedback', '평가를 완료했습니다.'))

        if evaluation.get('risk_assessment'):
            st.markdown("### ⚖️ 리스크 평가")
            st.write(evaluation['risk_assessment'])

        if evaluation.get('personalized_advice'):
            st.markdown("### 🎓 개인 맞춤 조언")
            st.write(evaluation['personalized_advice'])

        if evaluation.get("final_breakdown"):
            bd = evaluation["final_breakdown"]
            with st.expander("🧮 Score Breakdown (기준/근거 보기)", expanded=True):
                colx, coly, colz = st.columns(3)
                with colx:
                    st.metric("Base (Checklist)", f"{bd['base_score']}점")
                with coly:
                    st.metric("AI Adjustment", f"{bd['ai_adjustment']:+.1f}점")
                with colz:
                    st.metric("Final", f"{bd['final_score']}점")
                st.markdown("**품질축(0~1) & 근거**")
                dims = bd.get("ai_dimensions", {})
                rats = bd.get("ai_rationales", {})
                labels = {
                    "specificity": "Specificity",
                    "prioritization": "Prioritization",
                    "compliance_accuracy": "Compliance Accuracy",
                    "risk_reduction_plan": "Risk Reduction Plan",
                    "coherence_clarity": "Coherence / Clarity",
                }
                for k, label in labels.items():
                    st.write(f"- **{label}**: {float(dims.get(k,0)):.2f} — {rats.get(k,'')}")
                if bd.get("criteria_text"):
                    st.code(bd["criteria_text"])

        st.session_state.game_completed = True
        st.session_state.game_started = False

# 완료 화면
elif st.session_state.game_completed:
    st.success("🎉 시나리오 완료!")

    col1, col2, col3 = st.columns(3)
    with col1:
        last_score = st.session_state.game_history[-1]['evaluation']['score'] if st.session_state.game_history else 0
        st.metric("이번 점수", f"{last_score}점")
    with col2:
        st.metric("세션 누적 점수", f"{st.session_state.score}점")
    with col3:
        if st.session_state.game_history:
            recent_avg = sum(h['evaluation']['score'] for h in st.session_state.game_history[-5:]) / min(len(st.session_state.game_history), 5)
            st.metric("최근 평균", f"{recent_avg:.1f}점")

    current_stats = get_user_stats(st.session_state.username)
    current_rank = calculate_rank(current_stats["avg_score"], current_stats["games_played"])
    st.info(f"현재 등급(평균 점수 기준): **{current_rank}**  |  평균 {current_stats['avg_score']:.1f}점 / 플레이 {current_stats['games_played']}회")

    if st.session_state.get("last_evaluation"):
        evaluation = st.session_state.last_evaluation
        scenario = st.session_state.get("last_scenario", {"title": ""})
        user_answer = st.session_state.get("last_user_answer", "")
        st.markdown("## 📋 상세 평가 결과 (마지막 제출)")
        st.markdown(f"**시나리오:** {scenario.get('title','')}")
        st.markdown("### ✍️ 제출한 답변")
        st.write(user_answer)

        cA, cB = st.columns(2)
        with cA:
            if evaluation.get('strengths'):
                st.markdown("**✅ 잘한 점:**")
                for strength in evaluation['strengths']:
                    st.markdown(f"• {strength}")
            if evaluation.get('missing_points'):
                st.markdown("**💡 빠뜨린 중요 포인트:**")
                for point in evaluation['missing_points']:
                    st.markdown(f"• {point}")
        with cB:
            if evaluation.get('weaknesses'):
                st.markdown("**⚠️ 개선점:**")
                for weakness in evaluation['weaknesses']:
                    st.markdown(f"• {weakness}")
            if evaluation.get('improvement_suggestions'):
                st.markdown("**🎯 개선 제안:**")
                for suggestion in evaluation['improvement_suggestions']:
                    st.markdown(f"• {suggestion}")

        st.markdown("### 🤖 AI 전문가 피드백")
        st.info(evaluation.get('detailed_feedback', '평가를 완료했습니다.'))

        if evaluation.get('risk_assessment'):
            st.markdown("### ⚖️ 리스크 평가")
            st.write(evaluation['risk_assessment'])

        if evaluation.get('personalized_advice'):
            st.markdown("### 🎓 개인 맞춤 조언")
            st.write(evaluation['personalized_advice'])

        if evaluation.get("final_breakdown"):
            bd = evaluation["final_breakdown"]
            with st.expander("🧮 Score Breakdown (기준/근거 보기)", expanded=True):
                colx, coly, colz = st.columns(3)
                with colx:
                    st.metric("Base (Checklist)", f"{bd['base_score']}점")
                with coly:
                    st.metric("AI Adjustment", f"{bd['ai_adjustment']:+.1f}점")
                with colz:
                    st.metric("Final", f"{bd['final_score']}점")
                st.markdown("**품질축(0~1) & 근거**")
                dims = bd.get("ai_dimensions", {})
                rats = bd.get("ai_rationales", {})
                labels = {
                    "specificity": "Specificity",
                    "prioritization": "Prioritization",
                    "compliance_accuracy": "Compliance Accuracy",
                    "risk_reduction_plan": "Risk Reduction Plan",
                    "coherence_clarity": "Coherence / Clarity",
                }
                for k, label in labels.items():
                    st.write(f"- **{label}**: {float(dims.get(k,0)):.2f} — {rats.get(k,'')}")
                if bd.get("criteria_text"):
                    st.code(bd["criteria_text"])

    d1, d2, d3, d4 = st.columns(4)
    with d1:
        if st.button("🔄 다음 시나리오", type="primary"):
            with st.spinner("AI가 새로운 시나리오를 생성하고 있습니다..."):
                st.session_state.current_scenario = ai_instance.generate_scenario(
                    st.session_state.role_option,
                    st.session_state.difficulty,
                    st.session_state.game_history
                )
                st.session_state.game_completed = False
                st.session_state.game_started = True
                st.session_state.scenario_count += 1
                st.session_state.user_answer = ""
            st.rerun()
    with d2:
        if st.button("📊 AI 분석 리포트"):
            with st.spinner("AI가 개인 맞춤형 학습 분석을 생성하고 있습니다..."):
                learning_analysis = ai_instance.generate_learning_path(st.session_state.game_history)
            if 'overall_assessment' in learning_analysis:
                st.subheader("🎯 개인 맞춤 학습 분석")
                st.markdown("**📈 전반적 평가:**")
                st.info(learning_analysis['overall_assessment'])
                e1, e2 = st.columns(2)
                with e1:
                    if learning_analysis.get('strong_areas'):
                        st.markdown("**💪 강점 영역:**")
                        for area in learning_analysis['strong_areas']:
                            st.markdown(f"✅ {area}")
                with e2:
                    if learning_analysis.get('weak_areas'):
                        st.markdown("**📚 개선 영역:**")
                        for area in learning_analysis['weak_areas']:
                            st.markdown(f"📖 {area}")
                if 'priority_recommendations' in learning_analysis:
                    st.markdown("**🎯 우선순위 학습 추천:**")
                    for rec in learning_analysis['priority_recommendations']:
                        priority_color = {"높음": "🔴", "보통": "🟡", "낮음": "🟢"}[rec.get('priority', '보통')]
                        st.markdown(f"{priority_color} **{rec['title']}**")
                        st.markdown(f"   📝 {rec['description']}")
                        if rec.get('expected_impact'):
                            st.markdown(f"   💡 예상 효과: {rec['expected_impact']}")
                if learning_analysis.get('skill_development_path'):
                    st.markdown("**🛤️ 실력 향상 로드맵:**")
                    st.info(learning_analysis['skill_development_path'])
            else:
                st.info(learning_analysis.get('message', '분석 결과를 불러올 수 없습니다.'))
    with d3:
        if st.button("⚙️ 설정 변경"):
            st.session_state.game_completed = False
            st.session_state.game_started = False
            st.session_state.user_answer = ""
            st.rerun()
    with d4:
        if st.button("📈 전체 통계"):
            if st.session_state.game_history:
                st.subheader("🏆 플레이 통계")
                total_games = len(st.session_state.game_history)
                total_score = sum(h['evaluation']['score'] for h in st.session_state.game_history)
                avg_score = total_score / total_games
                t1, t2, t3 = st.columns(3)
                with t1:
                    st.metric("총 플레이", f"{total_games}회")
                with t2:
                    st.metric("평균 점수", f"{avg_score:.1f}점")
                with t3:
                    excellent_count = sum(1 for h in st.session_state.game_history if h['evaluation']['score'] >= 80)
                    st.metric("우수 답변", f"{excellent_count}회")

                st.markdown("**📊 점수 분포:**")
                excellent = sum(1 for h in st.session_state.game_history if h['evaluation']['score'] >= 80)
                good = sum(1 for h in st.session_state.game_history if 60 <= h['evaluation']['score'] < 80)
                average = sum(1 for h in st.session_state.game_history if 40 <= h['evaluation']['score'] < 60)
                poor = sum(1 for h in st.session_state.game_history if h['evaluation']['score'] < 40)
                p1, p2, p3, p4 = st.columns(4)
                with p1:
                    st.metric("우수 (80+)", f"{excellent}회")
                with p2:
                    st.metric("양호 (60-79)", f"{good}회")
                with p3:
                    st.metric("보통 (40-59)", f"{average}회")
                with p4:
                    st.metric("개선필요 (<40)", f"{poor}회")

                st.subheader("📝 최근 플레이 이력")
                for i, record in enumerate(reversed(st.session_state.game_history[-5:])):
                    score = record['evaluation']['score']
                    result_emoji = "🏆" if score >= 80 else "✅" if score >= 60 else "⚠️" if score >= 40 else "❌"
                    st.write(f"{result_emoji} {record['scenario']['title']} ({score}점)")
                    with st.expander("답변 보기"):
                        st.markdown("**📝 내 답변:**")
                        ua = record['user_answer']
                        st.write(ua[:200] + "..." if len(ua) > 200 else ua)
                        st.markdown("**🤖 AI 평가:**")
                        st.write(record['evaluation'].get('detailed_feedback', '평가 없음'))

st.divider()

# ================================
# 학습 리소스 섹션 (최근 10개 반영)
# ================================
with st.expander("📚 학습 리소스", expanded=True):
    tab1, = st.tabs(["📊 성과 추적"])
    with tab1:
        if st.session_state.game_history:
            last_n = min(10, len(st.session_state.game_history))
            recent_records = st.session_state.game_history[-last_n:]

            st.markdown("### 📈 개인 성과 분석 (최근 10개)")
            try:
                import plotly.graph_objects as go
                scores = [r['evaluation']['score'] for r in recent_records]
                scenarios = [f"시나리오 {len(st.session_state.game_history)-last_n+i+1}" for i in range(last_n)]
                fig = go.Figure()
                fig.add_trace(go.Scatter(
                    x=scenarios,
                    y=scores,
                    mode='lines+markers',
                    name='점수 추이',
                    line=dict(color='blue', width=3),
                    marker=dict(size=10, color=scores, colorscale='RdYlGn', showscale=True)
                ))
                fig.add_hline(y=80, line_dash="dash", line_color="green", annotation_text="우수 (80점)")
                fig.add_hline(y=60, line_dash="dash", line_color="orange", annotation_text="양호 (60점)")
                fig.add_hline(y=40, line_dash="dash", line_color="red", annotation_text="개선필요 (40점)")
                fig.update_layout(title="점수 추이 분석 (최근 10개)", xaxis_title="시나리오", yaxis_title="점수", height=400)
                st.plotly_chart(fig, use_container_width=True)
            except ImportError:
                scores = [r['evaluation']['score'] for r in recent_records]
                st.line_chart(scores)

            # 공격 유형별 평균 (최근 10개)
            attack_types = {}
            for r in recent_records:
                at = r['scenario']['attack_type']
                attack_types.setdefault(at, []).append(r['evaluation']['score'])
            if attack_types:
                st.markdown("**🎯 공격 유형별 평균 점수 (최근 10개):**")
                for at, scs in attack_types.items():
                    avg_s = sum(scs) / len(scs)
                    st.progress(min(max(avg_s / 100, 0), 1), text=f"{at}: {avg_s:.1f}점 (평가 {len(scs)}회)")

            # 강점/약점(최근 10개)
            all_strengths, all_weaknesses = [], []
            for r in recent_records:
                all_strengths.extend(r['evaluation'].get('strengths', []))
                all_weaknesses.extend(r['evaluation'].get('weaknesses', []))
            g1, g2 = st.columns(2)
            with g1:
                if all_strengths:
                    st.markdown("**💪 자주 언급되는 강점 (최근 10개):**")
                    counts = {}
                    for s in all_strengths: counts[s] = counts.get(s, 0) + 1
                    for s, cnt in sorted(counts.items(), key=lambda x: x[1], reverse=True)[:5]:
                        st.markdown(f"• {s} ({cnt}회)")
            with g2:
                if all_weaknesses:
                    st.markdown("**📚 자주 지적되는 약점 (최근 10개):**")
                    counts = {}
                    for w in all_weaknesses: counts[w] = counts.get(w, 0) + 1
                    for w, cnt in sorted(counts.items(), key=lambda x: x[1], reverse=True)[:5]:
                        st.markdown(f"• {w} ({cnt}회)")

# ================================
# AI 어시스턴트 채팅 (gpt-4o-mini) — 최근 1개만, 유저별
# ================================
st.divider()
st.subheader("💬 AI 보안 어드바이저")

chat_input = st.text_input(
    "보안 관련 질문을 하거나 답변 작성법에 대한 조언을 구하세요:",
    placeholder="예: 효과적인 인시던트 대응 절차 작성법을 알려주세요"
)

if st.button("💬 질문하기") and chat_input and ai_instance:
    with st.spinner("AI가 답변을 생성하고 있습니다..."):
        try:
            # 유저별 컨텍스트
            context = ""
            if st.session_state.game_history:
                recent_slice = st.session_state.game_history[-3:]
                recent_scenarios = [h['scenario']['title'] for h in recent_slice]
                recent_scores = [h['evaluation']['score'] for h in recent_slice]
                avg_recent_score = sum(recent_scores) / len(recent_scores) if recent_scores else 0
                context = f"사용자의 최근 경험한 시나리오: {', '.join(recent_scenarios)}, 최근 평균 점수: {avg_recent_score:.1f}점"
            response = ai_instance.client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {"role": "system", "content": f"당신은 금융보안 전문가입니다. 실무적이고 구체적인 조언을 제공하세요. {context}"},
                    {"role": "user", "content": chat_input}
                ],
                temperature=0.7,
                max_tokens=800
            )
            ai_response = response.choices[0].message.content
            # ✅ 최신 1개만, 유저별 저장
            st.session_state.chat_last = {"user": chat_input, "ai": ai_response, "ts": datetime.now()}
            st.session_state.chat_last_owner = st.session_state.username
        except Exception as e:
            st.error(f"AI 응답 생성 중 오류가 발생했습니다: {str(e)}")

# 최신 1개만 노출 (다른 유저 기록은 숨김)
if st.session_state.chat_last and st.session_state.chat_last_owner == st.session_state.username:
    last = st.session_state.chat_last
    st.markdown("#### 💭 최근 질문")
    st.markdown(f"**👤 질문:** {last['user']}")
    st.markdown(f"**🤖 AI 답변:** {last['ai']}")
    st.caption(f"⏰ {last['ts'].strftime('%H:%M:%S')}")

# 관리자 모드
if st.sidebar.checkbox("🔧 개발자 모드", help="디버깅 및 테스트용 기능"):
    with st.sidebar.expander("🛠️ 관리자 도구"):
        if st.button("🗑️ 게임 히스토리 초기화"):
            st.session_state.game_history = []
            st.session_state.score = 0
            st.session_state.scenario_count = 0
            st.session_state.user_answer = ""
            st.success("히스토리가 초기화되었습니다!")
        if st.button("📊 디버그 정보 표시"):
            st.json({
                "game_started": st.session_state.game_started,
                "game_completed": st.session_state.game_completed,
                "role": st.session_state.role_option,
                "difficulty": st.session_state.difficulty,
                "score": st.session_state.score,
                "scenario_count": st.session_state.scenario_count,
                "history_length": len(st.session_state.game_history),
                "user_answer_length": len(st.session_state.user_answer),
                "chat_last_owner": st.session_state.chat_last_owner
            })
        if st.button("🧪 API 연결 테스트"):
            try:
                test_response = ai_instance.client.chat.completions.create(
                    model="gpt-4o-mini",
                    messages=[{"role": "user", "content": "Hello, this is a test."}],
                    max_tokens=10
                )
                st.success("✅ API 연결 성공!")
            except Exception as e:
                st.error(f"❌ API 연결 실패: {e}")
        if st.session_state.get("current_scenario") and st.button("👁️ 평가 기준 미리보기"):
            st.markdown("**🎯 현재 시나리오 평가 기준:**")
            criteria = st.session_state.current_scenario.get('evaluation_criteria', {})
            for grade, info in criteria.items():
                st.markdown(f"**{grade.upper()}:** {info.get('description', '')}")
                if info.get('key_points'):
                    for point in info['key_points']:
                        st.markdown(f"  • {point}")

st.divider()
st.markdown("""
<div style='text-align: center; color: #666; font-size: 0.8em;'>
🤖 Fin Quest | Powered by OpenAI GPT | 금융보안팀 전용<br>
문의: security@fin.co.kr | 개발: AI보안교육팀
</div>
""", unsafe_allow_html=True)

if st.session_state.get("game_started") and not st.session_state.get("game_completed"):
    st.markdown("""
    <div style='position: fixed; bottom: 60px; right: 10px; background: rgba(0,123,255,0.9); color: white; padding: 10px; border-radius: 8px; font-size: 0.75em; max-width: 250px;'>
    💡 <strong>답변 작성 팁</strong><br>
    • 구체적인 단계별 절차 제시<br>
    • 우선순위와 근거 명시<br>
    • 관련 법규/정책 언급<br>
    • 리스크와 영향도 고려<br>
    • 후속 조치 방안 포함
    </div>
    """, unsafe_allow_html=True)

st.markdown("""
<div style='position: fixed; bottom: 10px; right: 10px; background: rgba(0,0,0,0.7); color: white; padding: 5px 10px; border-radius: 5px; font-size: 0.7em;'>
💡 Tip: R키로 새로고침, S키로 사이드바 토글
</div>
""", unsafe_allow_html=True)
