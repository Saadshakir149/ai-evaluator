# app.py - Complete Working Version
import asyncio
import os
import uuid
import logging
import traceback
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import aiofiles
from fastapi import FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from database import Evaluation, Project, Session, close_db_session, init_db, open_db_session
from evaluator import add_to_queue, start_worker
from exporter import export_rescue_csv, export_to_csv, export_to_excel, export_top50_csv
from pdf_extractor import extract_text_from_pdf

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

UPLOAD_DIR = Path("uploads")
RESULTS_DIR = Path("results")
UPLOAD_DIR.mkdir(exist_ok=True)
RESULTS_DIR.mkdir(exist_ok=True)
Path("static").mkdir(exist_ok=True)

worker_task = None

# WebSocket connection manager
class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[str, list[WebSocket]] = {}

    async def connect(self, websocket: WebSocket, session_id: str):
        try:
            await websocket.accept()
            if session_id not in self.active_connections:
                self.active_connections[session_id] = []
            self.active_connections[session_id].append(websocket)
            logger.info(f"WebSocket connected for session: {session_id}")
        except Exception as e:
            logger.error(f"WebSocket connection error: {e}")

    def disconnect(self, websocket: WebSocket, session_id: str):
        try:
            if session_id in self.active_connections:
                try:
                    self.active_connections[session_id].remove(websocket)
                except ValueError:
                    pass
            logger.info(f"WebSocket disconnected for session: {session_id}")
        except Exception as e:
            logger.error(f"WebSocket disconnect error: {e}")

    async def broadcast(self, session_id: str, message: dict):
        if session_id in self.active_connections:
            dead_connections = []
            for connection in self.active_connections[session_id]:
                try:
                    await connection.send_json(message)
                except Exception:
                    dead_connections.append(connection)
            for conn in dead_connections:
                self.disconnect(conn, session_id)


manager = ConnectionManager()


class OverrideRequest(BaseModel):
    human_score: float
    human_remarks: str = ""


class SettingsUpdateRequest(BaseModel):
    api_key: Optional[str] = None
    max_concurrent: int = 3
    rate_limit: int = 50


@asynccontextmanager
async def lifespan(app: FastAPI):
    global worker_task
    logger.info("=" * 60)
    logger.info("🚀 Starting ASH Awards AI Evaluation System...")
    logger.info("=" * 60)
    
    try:
        logger.info("Initializing database...")
        init_db()
        logger.info("✅ Database initialized")
        
        logger.info("Starting background worker...")
        worker_task = asyncio.create_task(start_worker())
        logger.info("✅ Background worker started")
        
        logger.info(f"📁 Uploads: {UPLOAD_DIR.absolute()}")
        logger.info(f"📁 Results: {RESULTS_DIR.absolute()}")
        logger.info("=" * 60)
        logger.info("✅ System ready! Waiting for requests...")
        logger.info("=" * 60)
        
        yield
        
    except Exception as e:
        logger.error(f"Startup error: {e}")
        logger.error(traceback.format_exc())
        raise
    finally:
        logger.info("Shutting down...")
        if worker_task:
            worker_task.cancel()
            logger.info("Worker cancelled")


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/", response_class=HTMLResponse)
async def root():
    frontend_path = Path("static/index.html")
    if frontend_path.exists():
        return frontend_path.read_text(encoding="utf-8")
    return HTMLResponse("<h1>ASH Awards AI Evaluation System</h1><p>Frontend not found.</p>")


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "message": "System running"}


@app.post("/api/upload")
async def upload_files(files: List[UploadFile] = File(...), session_name: str = Form(...)):
    logger.info(f"📤 Upload: {session_name}, {len(files)} files")
    
    session_id = str(uuid.uuid4())
    db = open_db_session()
    
    try:
        session = Session(id=session_id, name=session_name, total_files=len(files), created_at=datetime.now())
        db.add(session)
        db.commit()
        logger.info(f"Session created: {session_id}")
        
        for file in files:
            if not file.filename.endswith(".pdf"):
                continue
            
            file_path = UPLOAD_DIR / f"{session_id}_{file.filename}"
            content = await file.read()
            with open(file_path, "wb") as f:
                f.write(content)
            
            extracted_text, method = extract_text_from_pdf(str(file_path))
            
            project = Project(
                session_id=session_id,
                filename=file.filename,
                file_path=str(file_path),
                extracted_text=extracted_text[:50000],
                extraction_method=method,
                status="pending",
            )
            db.add(project)
            db.commit()
            add_to_queue(project.id, session_id)
            logger.info(f"Added to queue: {file.filename}")
        
        session.status = "processing"
        db.commit()
        
        return {"session_id": session_id, "total_files": len(files), "message": "Processing started"}
        
    except Exception as e:
        logger.error(f"Upload error: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        close_db_session(db)


@app.get("/api/sessions")
async def list_sessions():
    db = open_db_session()
    try:
        sessions = db.query(Session).order_by(Session.created_at.desc()).all()
        return [
            {
                "session_id": s.id,
                "name": s.name,
                "total": s.total_files,
                "completed": s.processed,
                "failed": s.failed,
                "status": s.status,
                "created_at": s.created_at.isoformat(),
            }
            for s in sessions
        ]
    finally:
        close_db_session(db)


@app.get("/api/session/{session_id}/progress")
async def get_progress(session_id: str):
    db = open_db_session()
    try:
        total = db.query(Project).filter(Project.session_id == session_id).count()
        completed = db.query(Project).filter(Project.session_id == session_id, Project.status == "completed").count()
        failed = db.query(Project).filter(Project.session_id == session_id, Project.status == "failed").count()
        processing = db.query(Project).filter(Project.session_id == session_id, Project.status == "processing").count()
        waiting = total - completed - failed - processing
        percent = (completed / total * 100) if total > 0 else 0

        processing_projects = db.query(Project).filter(
            Project.session_id == session_id, Project.status == "processing"
        ).limit(5).all()
        
        last_completed = db.query(Project).filter(
            Project.session_id == session_id, Project.status == "completed"
        ).order_by(Project.processed_at.desc()).first()

        last_info = None
        if last_completed:
            eval_record = db.query(Evaluation).filter(Evaluation.project_id == last_completed.id).first()
            if eval_record:
                last_info = {
                    "filename": last_completed.filename,
                    "project_name": eval_record.project_name,
                    "verdict": eval_record.verdict,
                    "score": eval_record.weighted_total,
                }

        return {
            "session_id": session_id,
            "total": total,
            "completed": completed,
            "failed": failed,
            "processing": processing,
            "waiting": waiting,
            "percent": round(percent, 1),
            "estimated_minutes_remaining": int(waiting / 3 * 5 / 60) if waiting > 0 else 0,
            "current_processing": [p.filename for p in processing_projects],
            "last_completed": last_info,
        }
    finally:
        close_db_session(db)


@app.get("/api/session/{session_id}/results")
async def get_results(
    session_id: str,
    verdict: Optional[str] = None,
    category: Optional[str] = None,
    min_score: Optional[float] = None,
    max_score: Optional[float] = None,
    page: int = 1,
    per_page: int = 50,
):
    db = open_db_session()
    try:
        query = db.query(Evaluation).join(Project).filter(Project.session_id == session_id)
        if verdict:
            query = query.filter(Evaluation.verdict == verdict)
        if category:
            query = query.filter(Evaluation.category == category)
        if min_score is not None:
            query = query.filter(Evaluation.weighted_total >= min_score)
        if max_score is not None:
            query = query.filter(Evaluation.weighted_total <= max_score)

        total = query.count()
        evaluations = query.order_by(Evaluation.weighted_total.desc()).offset((page - 1) * per_page).limit(per_page).all()

        return {
            "total": total,
            "page": page,
            "per_page": per_page,
            "results": [
                {
                    "id": e.id,
                    "ranking": e.ranking,
                    "project_name": e.project_name,
                    "student_name": e.student_name,
                    "domain": e.domain,
                    "score": e.weighted_total,
                    "score_40": e.score_40_scale,
                    "category": e.category,
                    "verdict": e.verdict,
                    "flags": e.flags,
                    "judge_style_remark": e.judge_style_remark,
                    "c1_score": e.c1_score,
                    "c2_score": e.c2_score,
                    "c3_score": e.c3_score,
                    "c4_score": e.c4_score,
                    "c1_note": e.c1_note,
                    "c2_note": e.c2_note,
                    "c3_note": e.c3_note,
                    "c4_note": e.c4_note,
                    "recommendation": e.recommendation,
                    "prototype_status": e.prototype_status,
                    "market_competitor": e.market_competitor,
                    "rescue_potential": e.rescue_potential,
                }
                for e in evaluations
            ],
        }
    finally:
        close_db_session(db)


@app.post("/api/session/{session_id}/retry-failed")
async def retry_failed(session_id: str):
    logger.info(f"Retry failed for session {session_id}")
    db = open_db_session()
    try:
        failed_projects = db.query(Project).filter(Project.session_id == session_id, Project.status == "failed").all()
        logger.info(f"Found {len(failed_projects)} failed projects")
        
        for project in failed_projects:
            project.status = "pending"
            db.commit()
            add_to_queue(project.id, session_id)
            logger.info(f"Retrying: {project.filename}")
        
        return {"message": f"Retrying {len(failed_projects)} failed jobs"}
    finally:
        close_db_session(db)


@app.get("/api/session/{session_id}/export/csv")
async def export_csv_endpoint(session_id: str):
    filepath = export_to_csv(session_id, str(RESULTS_DIR))
    return FileResponse(filepath, media_type="text/csv", filename=f"ash_results_{session_id[:8]}.csv")


@app.get("/api/session/{session_id}/export/excel")
async def export_excel_endpoint(session_id: str):
    filepath = export_to_excel(session_id, str(RESULTS_DIR))
    return FileResponse(filepath, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", filename=f"ash_results_{session_id[:8]}.xlsx")


@app.get("/api/session/{session_id}/export/top50-csv")
async def export_top50_csv_endpoint(session_id: str):
    filepath = export_top50_csv(session_id, str(RESULTS_DIR))
    return FileResponse(filepath, media_type="text/csv", filename=f"ash_top50_{session_id[:8]}.csv")


@app.get("/api/session/{session_id}/export/rescue-csv")
async def export_rescue_csv_endpoint(session_id: str):
    filepath = export_rescue_csv(session_id, str(RESULTS_DIR))
    return FileResponse(filepath, media_type="text/csv", filename=f"ash_rescue_{session_id[:8]}.csv")


@app.get("/api/settings")
async def get_settings():
    from dotenv import load_dotenv
    load_dotenv()
    return {
        "api_key_set": bool(os.getenv("ANTHROPIC_API_KEY")),
        "max_concurrent": int(os.getenv("MAX_CONCURRENT", "3")),
        "rate_limit": int(os.getenv("RATE_LIMIT", "50")),
    }


@app.put("/api/settings")
async def update_settings(payload: SettingsUpdateRequest):
    env_path = Path(".env")
    env_vars = {}
    if env_path.exists():
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                if "=" in line and not line.startswith("#"):
                    k, v = line.strip().split("=", 1)
                    env_vars[k] = v
    
    if payload.api_key:
        env_vars["GROQ_API_KEY"] = payload.api_key
    env_vars["MAX_CONCURRENT"] = str(payload.max_concurrent)
    env_vars["RATE_LIMIT"] = str(payload.rate_limit)
    
    with open(env_path, "w", encoding="utf-8") as f:
        for k, v in env_vars.items():
            f.write(f"{k}={v}\n")
    
    os.environ.update(env_vars)
    return {"message": "Settings saved"}


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    await manager.connect(websocket, session_id)
    try:
        while True:
            try:
                # Get progress directly without API call
                db = open_db_session()
                total = db.query(Project).filter(Project.session_id == session_id).count()
                completed = db.query(Project).filter(Project.session_id == session_id, Project.status == "completed").count()
                failed = db.query(Project).filter(Project.session_id == session_id, Project.status == "failed").count()
                processing = db.query(Project).filter(Project.session_id == session_id, Project.status == "processing").count()
                waiting = total - completed - failed - processing
                percent = (completed / total * 100) if total > 0 else 0
                
                processing_projects = db.query(Project).filter(
                    Project.session_id == session_id, Project.status == "processing"
                ).limit(5).all()
                
                last_completed = db.query(Project).filter(
                    Project.session_id == session_id, Project.status == "completed"
                ).order_by(Project.processed_at.desc()).first()
                
                last_info = None
                if last_completed:
                    eval_record = db.query(Evaluation).filter(Evaluation.project_id == last_completed.id).first()
                    if eval_record:
                        last_info = {
                            "filename": last_completed.filename,
                            "project_name": eval_record.project_name,
                            "verdict": eval_record.verdict,
                            "score": eval_record.weighted_total,
                        }
                
                close_db_session(db)
                
                status = {
                    "session_id": session_id,
                    "total": total,
                    "completed": completed,
                    "failed": failed,
                    "processing": processing,
                    "waiting": waiting,
                    "percent": round(percent, 1),
                    "estimated_minutes_remaining": int(waiting / 3 * 5 / 60) if waiting > 0 else 0,
                    "current_processing": [p.filename for p in processing_projects],
                    "last_completed": last_info,
                }
                await manager.broadcast(session_id, status)
                await asyncio.sleep(2)
            except Exception as e:
                logger.warning(f"WebSocket broadcast error: {e}")
                await asyncio.sleep(2)
    except WebSocketDisconnect:
        manager.disconnect(websocket, session_id)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)