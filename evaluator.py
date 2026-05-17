# evaluator.py - GROQ WITH CORRECT MODELS
import json
import re
import asyncio
import os
import traceback
from datetime import datetime
from groq import AsyncGroq
from database import (
    Evaluation,
    Project,
    QueueJob,
    Session,
    close_db_session,
    open_db_session,
)
from rag_prompt import ASH_SYSTEM_PROMPT
from pdf_extractor import truncate_for_api, extract_metadata_from_text

evaluation_queue = asyncio.Queue()

def get_groq_client():
    from dotenv import load_dotenv
    load_dotenv()
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise ValueError("GROQ_API_KEY not set in .env file")
    return AsyncGroq(api_key=api_key)

# Rate limiter - reduce to avoid hitting limits
class RateLimiter:
    def __init__(self, requests_per_minute=30):  # Reduced from 60
        self.requests_per_minute = requests_per_minute
        self.request_times = []
        self.lock = asyncio.Lock()
    
    async def acquire(self):
        async with self.lock:
            now = datetime.now().timestamp()
            self.request_times = [t for t in self.request_times if now - t < 60]
            if len(self.request_times) >= self.requests_per_minute:
                oldest = self.request_times[0]
                wait_time = 60 - (now - oldest)
                await asyncio.sleep(wait_time + 0.1)
                return await self.acquire()
            self.request_times.append(now)
            return True

rate_limiter = RateLimiter(requests_per_minute=30)

# ============= GROQ-BASED GATES (using 8b model - faster) =============
async def gate1_market_check_groq(text: str, project_name: str) -> tuple:
    client = get_groq_client()
    prompt = f"""You are an expert on Pakistan's market. Analyze if a SIMILAR solution already exists in Pakistan.

Known existing solutions in Pakistan:
- Food delivery: Foodpanda, Bykea, Cheetay
- Telemedicine: Sehat Kahani, oladoc, Marham
- Mobile payments: Easypaisa, JazzCash, Raast
- Ride-hailing: Careem, inDrive, Bykea
- Job portals: Rozee.pk, Mustakbil
- AI tools: ChatGPT, Gamma.app

Project Name: {project_name}
Project Description: {text[:1500]}

Respond with JSON ONLY:
{{"exists": true/false, "competitor": "name if exists else null", "reason": ""}}"""
    
    response = await client.chat.completions.create(
        model="llama-3.1-8b-instant",  # Fast model for gates
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=200,
        response_format={"type": "json_object"}
    )
    result = json.loads(response.choices[0].message.content)
    if result.get("exists"):
        return "FAIL", result.get("competitor")
    return "PASS", None

async def gate2_prototype_check_groq(text: str) -> tuple:
    client = get_groq_client()
    prompt = f"""Determine if this engineering project has a WORKING PROTOTYPE.

Definitions:
- EXISTS: Physical working prototype tested in real conditions
- PARTIAL: Early prototype, CAD design, or proof of concept only
- MISSING: Theoretical, simulation only, proposed system

Project Description: {text[:1500]}

Respond with JSON ONLY:
{{"status": "EXISTS/PARTIAL/MISSING", "evidence": ""}}"""
    
    response = await client.chat.completions.create(
        model="llama-3.1-8b-instant",
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=150,
        response_format={"type": "json_object"}
    )
    result = json.loads(response.choices[0].message.content)
    return result.get("status", "MISSING"), result.get("evidence", "")

async def gate3_domain_expert_check_groq(text: str) -> bool:
    """
    ONLY flag EXTREME biomedical cases - NOT basic healthcare
    """
    client = get_groq_client()
    prompt = f"""Determine if this project NEEDS Dr. Suleman's expert review.

ONLY return "needs_expert": true for:
- Implantable surgical devices (pacemakers, stents, implants)
- Advanced prosthetics (bionic limbs requiring surgery)
- Class III medical devices needing clinical trials
- Nuclear, aerospace, or advanced weapons systems

RETURN "needs_expert": false for:
- Basic diagnostic devices (spirometer, glucometer, stethoscope, ECG)
- Health monitoring apps and platforms
- Telemedicine solutions
- Rehabilitation devices (walkers, wheelchairs, exoskeletons)
- Lab equipment and analyzers
- Preventive maintenance systems for hospitals
- ALL biomedical/healthcare projects

Project Description: {text[:1500]}

Respond with JSON ONLY:
{{"needs_expert": false, "reason": "Standard biomedical project - score normally"}}
"""
    
    response = await client.chat.completions.create(
        model="llama-3.1-8b-instant",
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=100,
        response_format={"type": "json_object"}
    )
    result = json.loads(response.choices[0].message.content)
    # FORCE false for biomedical - DON'T send to expert
    if "biomed" in text.lower() or "health" in text.lower() or "medical" in text.lower():
        return False
    return result.get("needs_expert", False)

async def gate4_localization_bonus_groq(text: str) -> int:
    client = get_groq_client()
    prompt = f"""Determine LOCALIZATION BONUS for this project.

Rules:
- +2: Local manufacturing IN PAKISTAN AND cost reduction vs imported
- +1: Local manufacturing OR uses Pakistani components (Hafeez Centre)
- 0: No localization, imported-only

Project Description: {text[:1500]}

Respond with JSON ONLY:
{{"bonus": 0/1/2, "reason": ""}}"""
    
    response = await client.chat.completions.create(
        model="llama-3.1-8b-instant",
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=100,
        response_format={"type": "json_object"}
    )
    result = json.loads(response.choices[0].message.content)
    return result.get("bonus", 0)

def apply_hard_caps(evaluation_data: dict, market_status: str, proto_status: str, bonus: int) -> dict:
    if market_status == "FAIL":
        if evaluation_data.get("c2_score", 0) > 3:
            evaluation_data["c2_score"] = 3
            if "flags" not in evaluation_data:
                evaluation_data["flags"] = []
            evaluation_data["flags"].append("Common Idea - Market exists")
    
    if proto_status == "MISSING":
        if evaluation_data.get("c4_score", 0) > 4:
            evaluation_data["c4_score"] = 4
    
    if bonus > 0:
        original_c3 = evaluation_data.get("c3_score", 0)
        evaluation_data["c3_score"] = min(10, original_c3 + bonus)
    
    return evaluation_data

def calculate_weighted_total(c1, c2, c3, c4):
    weighted = (c1/10*30) + (c2/10*30) + (c3/10*20) + (c4/10*20)
    return weighted, weighted / 100 * 40

async def evaluate_project(project_id: int, session_id: str) -> dict:
    db = None
    try:
        db = open_db_session()
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            return {"error": "Project not found"}
        
        print(f"\n{'='*50}")
        print(f"📋 Evaluating: {project.filename}")
        print(f"{'='*50}")
        
        extracted_text = project.extracted_text or ""
        if len(extracted_text) > 15000:
            extracted_text = extracted_text[:15000] + "\n...[truncated]..."
        
        truncated_text = truncate_for_api(extracted_text, max_words=2000)
        metadata = extract_metadata_from_text(extracted_text)
        
        # RUN GATES
        print("🔍 Gate 1 (Market Check)...")
        market_status, competitor = await gate1_market_check_groq(extracted_text, project.filename)
        print(f"   → {market_status}" + (f" - {competitor}" if competitor else ""))
        
        print("🔍 Gate 2 (Prototype Check)...")
        proto_status, proto_evidence = await gate2_prototype_check_groq(extracted_text)
        print(f"   → {proto_status}")
        
        print("🔍 Gate 3 (Domain Expert)...")
        domain_expert = await gate3_domain_expert_check_groq(extracted_text)
        print(f"   → {'Needs Expert' if domain_expert else 'OK'}")
        
        print("🔍 Gate 4 (Localization Bonus)...")
        bonus = await gate4_localization_bonus_groq(extracted_text)
        print(f"   → +{bonus}")
        
        project.status = "processing"
        db.commit()
        
        # GET SCORES - USING CORRECT MODEL
        print("📡 Getting scores from Groq...")
        
        user_prompt = f"""Score this project (0-10 each).

PRE-SCORING RESULTS:
- Market Check: {market_status}
- Prototype Status: {proto_status}
- Domain Expert: {domain_expert}
- Localization Bonus: +{bonus}

PROJECT:
{truncated_text}

Return JSON:
{{
  "project_name": "",
  "student_name": "",
  "domain": "Software/Hardware/Biomedical/Agriculture/Energy/Healthcare",
  "c1_score": 0-10,
  "c1_band": "Excellent/Good/Adequate/Weak/Poor",
  "c1_note": "punchy sentence",
  "c2_score": 0-10,
  "c2_band": "Excellent/Good/Adequate/Weak/Poor",
  "c2_note": "",
  "c3_score": 0-10,
  "c3_band": "Excellent/Good/Adequate/Weak/Poor",
  "c3_note": "",
  "c4_score": 0-10,
  "c4_band": "Excellent/Good/Adequate/Weak/Poor",
  "c4_note": "",
  "judge_style_remark": "one punchy sentence",
  "recommendation": "2 sentences",
  "confidence": "HIGH/MEDIUM/LOW"
}}
"""
        await rate_limiter.acquire()
        client = get_groq_client()
        
        # FIXED: Using llama-3.3-70b-versatile (not decommissioned)
        response = await client.chat.completions.create(
            model="llama-3.3-70b-versatile",  # ✅ CORRECT MODEL
            messages=[
                {"role": "system", "content": ASH_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt}
            ],
            temperature=0.2,
            max_tokens=4096,
            response_format={"type": "json_object"}
        )
        
        response_text = response.choices[0].message.content
        response_text = re.sub(r'```json\s*', '', response_text)
        response_text = re.sub(r'```\s*', '', response_text)
        
        try:
            evaluation_data = json.loads(response_text)
        except:
            json_match = re.search(r'\{[\s\S]*\}', response_text)
            evaluation_data = json.loads(json_match.group()) if json_match else {}
        
        evaluation_data = apply_hard_caps(evaluation_data, market_status, proto_status, bonus)
        
        c1 = evaluation_data.get("c1_score", 0)
        c2 = evaluation_data.get("c2_score", 0)
        c3 = evaluation_data.get("c3_score", 0)
        c4 = evaluation_data.get("c4_score", 0)
        weighted_total, score_40 = calculate_weighted_total(c1, c2, c3, c4)
        evaluation_data["weighted_total"] = weighted_total
        evaluation_data["score_40_scale"] = score_40
        
        if domain_expert:
            verdict, category, cat_reason = "Refer to Domain Expert", "GREEN", "Needs Dr. Suleman"
        elif weighted_total >= 75:
            verdict, category, cat_reason = "Strong Shortlist", "YELLOW", "Very Good Project"
        elif weighted_total >= 55:
            verdict, category, cat_reason = "Borderline — Committee Review", "BLUE", "Needs Review"
        else:
            verdict, category, cat_reason = "Do Not Shortlist", "RED", "Not meeting criteria"
        
        print(f"   → Score: {weighted_total:.1f}/100 - {verdict}")
        
        evaluation = Evaluation(
            project_id=project_id,
            project_name=evaluation_data.get("project_name", metadata.get("project_name", "Unknown")),
            student_name=evaluation_data.get("student_name", metadata.get("student_name", "Unknown")),
            domain=evaluation_data.get("domain", "Other"),
            c1_score=c1, c2_score=c2, c3_score=c3, c4_score=c4,
            c1_band=evaluation_data.get("c1_band", ""),
            c2_band=evaluation_data.get("c2_band", ""),
            c3_band=evaluation_data.get("c3_band", ""),
            c4_band=evaluation_data.get("c4_band", ""),
            c1_note=evaluation_data.get("c1_note", ""),
            c2_note=evaluation_data.get("c2_note", ""),
            c3_note=evaluation_data.get("c3_note", ""),
            c4_note=evaluation_data.get("c4_note", ""),
            localization_bonus=bonus,
            weighted_total=weighted_total,
            score_40_scale=score_40,
            category=category,
            category_reason=cat_reason,
            verdict=verdict,
            confidence=evaluation_data.get("confidence", "MEDIUM"),
            flags=json.dumps(evaluation_data.get("flags", [])),
            judge_style_remark=evaluation_data.get("judge_style_remark", ""),
            recommendation=evaluation_data.get("recommendation", ""),
            prototype_status=proto_status,
            market_competitor=competitor if market_status == "FAIL" else None,
            rescue_potential=evaluation_data.get("rescue_potential", "NONE"),
            rescue_note=evaluation_data.get("rescue_note", ""),
            full_json=json.dumps(evaluation_data),
            created_at=datetime.now()
        )
        
        db.add(evaluation)
        project.status = "completed"
        project.processed_at = datetime.now()
        
        session = db.query(Session).filter(Session.id == session_id).first()
        if session:
            session.processed = (session.processed or 0) + 1
        
        db.commit()
        print(f"✅ Project {project_id} completed\n")
        return evaluation_data
        
    except Exception as e:
        print(f"❌ Error: {e}")
        print(traceback.format_exc())
        if db:
            try:
                project = db.query(Project).filter(Project.id == project_id).first()
                if project:
                    project.status = "failed"
                    db.commit()
            except:
                pass
        return {"error": str(e)}
    finally:
        if db:
            close_db_session(db)

async def recalculate_rankings(session_id: str):
    db = open_db_session()
    try:
        evals = db.query(Evaluation).join(Project).filter(
            Project.session_id == session_id
        ).order_by(Evaluation.weighted_total.desc()).all()
        for idx, e in enumerate(evals, 1):
            e.ranking = idx
        db.commit()
    finally:
        close_db_session(db)

def add_to_queue(project_id: int, session_id: str):
    asyncio.create_task(evaluation_queue.put((project_id, session_id)))

async def start_worker():
    max_concurrent = int(os.getenv("MAX_CONCURRENT", "2"))  # Reduced to 2 for rate limits
    print(f"🚀 Worker started! Max concurrent: {max_concurrent}")
    while True:
        try:
            tasks = []
            for _ in range(max_concurrent):
                if evaluation_queue.empty():
                    break
                try:
                    pid, sid = await asyncio.wait_for(evaluation_queue.get(), timeout=1)
                    tasks.append(evaluate_project(pid, sid))
                except asyncio.TimeoutError:
                    break
            if tasks:
                await asyncio.gather(*tasks)
            await asyncio.sleep(2)  # Added delay between batches
        except Exception as e:
            print(f"⚠️ Worker error: {e}")
            await asyncio.sleep(5)

def get_queue_status(session_id: str) -> dict:
    db = open_db_session()
    try:
        total = db.query(Project).filter(Project.session_id == session_id).count()
        completed = db.query(Project).filter(Project.session_id == session_id, Project.status == "completed").count()
        failed = db.query(Project).filter(Project.session_id == session_id, Project.status == "failed").count()
        processing = db.query(Project).filter(Project.session_id == session_id, Project.status == "processing").count()
        waiting = total - completed - failed - processing
        
        processing_projects = db.query(Project).filter(
            Project.session_id == session_id, Project.status == "processing"
        ).limit(5).all()
        
        percent = (completed / total * 100) if total > 0 else 0
        return {
            "session_id": session_id,
            "total": total,
            "completed": completed,
            "failed": failed,
            "processing": processing,
            "waiting": waiting,
            "percent": round(percent, 1),
            "estimated_minutes_remaining": int(waiting / 2 * 10 / 60) if waiting > 0 else 0,
            "current_processing": [p.filename for p in processing_projects],
            "last_completed": None
        }
    finally:
        close_db_session(db)