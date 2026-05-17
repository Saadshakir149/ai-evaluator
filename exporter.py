import csv
import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from database import Evaluation, Project, close_db_session, open_db_session


def export_to_csv(session_id: str, output_dir: str) -> str:
    db = open_db_session()
    evaluations = (
        db.query(Evaluation)
        .join(Project)
        .filter(Project.session_id == session_id)
        .order_by(Evaluation.ranking.asc())
        .all()
    )

    output_path = (
        Path(output_dir) / f"ash_results_{session_id[:8]}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    )

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "Project ID",
                "Student Name",
                "Project Ranking",
                "Project Name",
                "Evaluator I (Abbas)",
                "Umair Ahmed",
                "Amir Iqbal",
                "Ayaz Mirza",
                "Tariq Khan",
                "Average Score (Total)",
                "Quick Remarks (Justification)",
                "Category",
                "Flags",
                "Domain",
                "Verdict",
                "C1 Score",
                "C2 Score",
                "C3 Score",
                "C4 Score",
                "Prototype Status",
                "Market Competitor",
                "Rescue Potential",
                "Recommendation",
            ]
        )

        for e in evaluations:
            flags_list = json.loads(e.flags) if e.flags else []
            writer.writerow(
                [
                    e.project_id,
                    e.student_name,
                    e.ranking,
                    e.project_name,
                    "",
                    "",
                    "",
                    "",
                    "",
                    round(e.weighted_total, 2),
                    e.judge_style_remark,
                    e.category,
                    "; ".join(flags_list),
                    e.domain,
                    e.verdict,
                    e.c1_score,
                    e.c2_score,
                    e.c3_score,
                    e.c4_score,
                    e.prototype_status,
                    e.market_competitor or "",
                    e.rescue_potential,
                    e.recommendation[:500] if e.recommendation else "",
                ]
            )

    close_db_session(db)
    return str(output_path)


def export_to_excel(session_id: str, output_dir: str) -> str:
    db = open_db_session()
    evaluations = (
        db.query(Evaluation)
        .join(Project)
        .filter(Project.session_id == session_id)
        .order_by(Evaluation.ranking.asc())
        .all()
    )

    all_results = []
    top50_results = []
    borderline_results = []
    rescue_results = []

    for e in evaluations:
        flags_list = json.loads(e.flags) if e.flags else []
        row = {
            "Project ID": e.project_id,
            "Student Name": e.student_name,
            "Ranking": e.ranking,
            "Project Name": e.project_name,
            "Domain": e.domain,
            "C1 Score": e.c1_score,
            "C1 Note": e.c1_note,
            "C2 Score": e.c2_score,
            "C2 Note": e.c2_note,
            "C3 Score": e.c3_score,
            "C3 Note": e.c3_note,
            "C4 Score": e.c4_score,
            "C4 Note": e.c4_note,
            "Weighted Total": round(e.weighted_total, 2),
            "Score/40": round(e.score_40_scale, 2),
            "Category": e.category,
            "Verdict": e.verdict,
            "Flags": "; ".join(flags_list),
            "Quick Remarks": e.judge_style_remark,
            "Recommendation": e.recommendation,
            "Prototype Status": e.prototype_status,
            "Market Competitor": e.market_competitor or "",
            "Rescue Potential": e.rescue_potential,
            "Rescue Note": e.rescue_note,
        }
        all_results.append(row)

        if e.ranking and e.ranking <= 50:
            top50_results.append(row)
        if e.verdict == "Borderline — Committee Review":
            borderline_results.append(row)
        if e.rescue_potential == "HIGH":
            rescue_results.append(row)

    output_path = (
        Path(output_dir) / f"ash_results_{session_id[:8]}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    )

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        pd.DataFrame(all_results).to_excel(writer, sheet_name="All Results", index=False)
        pd.DataFrame(top50_results).to_excel(writer, sheet_name="Top 50 Shortlist", index=False)
        pd.DataFrame(borderline_results).to_excel(writer, sheet_name="Borderline Cases", index=False)
        pd.DataFrame(rescue_results).to_excel(writer, sheet_name="Rescue Candidates", index=False)

    close_db_session(db)
    return str(output_path)


def export_top50_csv(session_id: str, output_dir: str) -> str:
    db = open_db_session()
    evaluations = (
        db.query(Evaluation)
        .join(Project)
        .filter(Project.session_id == session_id)
        .order_by(Evaluation.weighted_total.desc())
        .limit(50)
        .all()
    )

    output_path = (
        Path(output_dir) / f"ash_top50_{session_id[:8]}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    )

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["Rank", "Project Name", "Student Name", "Score", "Verdict", "Category", "Quick Remarks"])
        for i, e in enumerate(evaluations, 1):
            writer.writerow([i, e.project_name, e.student_name, round(e.weighted_total, 2), e.verdict, e.category, e.judge_style_remark])

    close_db_session(db)
    return str(output_path)


def export_rescue_csv(session_id: str, output_dir: str) -> str:
    db = open_db_session()
    evaluations = (
        db.query(Evaluation)
        .join(Project)
        .filter(Project.session_id == session_id, Evaluation.rescue_potential == "HIGH")
        .all()
    )

    output_path = (
        Path(output_dir) / f"ash_rescue_{session_id[:8]}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    )

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["Rank", "Project Name", "Student Name", "Score", "Rescue Note", "Recommendation"])
        for e in evaluations:
            writer.writerow([e.ranking, e.project_name, e.student_name, round(e.weighted_total, 2), e.rescue_note, e.recommendation])

    close_db_session(db)
    return str(output_path)
