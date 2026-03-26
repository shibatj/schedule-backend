import sys
import os
import csv
import re
import asyncio
from pathlib import Path
from typing import List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from playwright.async_api import async_playwright

# บังคับใช้ระบบอักขระแบบ UTF-8
sys.stdout.reconfigure(encoding='utf-8')

# ==========================================
# 1. ส่วนจัดการฐานข้อมูล CSV (CSVDatabase)
# ==========================================
class CSVDatabase:
    def __init__(self, db_folder="data"):
        self.db_folder = db_folder
        self.tables = {
            "Student": ["Stu ID", "FirstName", "LastName", "Password"],
            "Subject": ["ID", "Subj_ID", "SubjName", "Section"],
            "Assignment": ["Assign ID", "Description", "create_at", "Priority", "due date", "ID"],
            "Submission": ["Submit_ID", "Status", "Submit at", "Assign ID", "Stu ID"],
            "Teacher": ["Teacher_ID", "TName", "Password"],
            "Class": ["Class ID", "Day", "Room", "StartTime", "EndTime", "Teacher ID", "ID", "Stu_ID"]
        }
        self._init_db()

    def _init_db(self):
        Path(self.db_folder).mkdir(parents=True, exist_ok=True)
        for table_name, columns in self.tables.items():
            file_path = os.path.join(self.db_folder, f"{table_name}.csv")
            if not os.path.exists(file_path):
                with open(file_path, mode='w', newline='', encoding='utf-8') as f:
                    csv.writer(f).writerow(columns)

    def read_table(self, table_name):
        file_path = os.path.join(self.db_folder, f"{table_name}.csv")
        data = []
        with open(file_path, mode='r', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                data.append(row)
        return data

    def write_table(self, table_name, data_list):
        file_path = os.path.join(self.db_folder, f"{table_name}.csv")
        with open(file_path, mode='w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=self.tables[table_name])
            writer.writeheader()
            writer.writerows(data_list)

    def upsert_assignment(self, assign_id, description, subj_id):
        assignments = self.read_table("Assignment")
        found = False
        for row in assignments:
            if row["Assign ID"] == str(assign_id):
                row["Description"] = description
                row["ID"] = str(subj_id)
                found = True
                break
        if not found:
            assignments.append({
                "Assign ID": str(assign_id), "Description": description,
                "create_at": "", "Priority": "Normal", "due date": "", "ID": str(subj_id)
            })
        self.write_table("Assignment", assignments)

    def upsert_submission(self, assign_id, stu_id, status):
        submissions = self.read_table("Submission")
        found = False
        for row in submissions:
            if row["Assign ID"] == str(assign_id) and row["Stu ID"] == str(stu_id):
                row["Status"] = status
                found = True
                break
        if not found:
            submissions.append({
                "Submit_ID": str(len(submissions) + 1), "Status": status,
                "Submit at": "", "Assign ID": str(assign_id), "Stu ID": str(stu_id)
            })
        self.write_table("Submission", submissions)

# ==========================================
# 2. ส่วนดึงข้อมูลด้วย Playwright (Scraper)
# ==========================================
BASE = "https://e-learning.hcu.ac.th"
LOGIN_URL = f"{BASE}/moodle/login/index.php"
MY_COURSES_URL = f"{BASE}/moodle/my/"

def normalize_space(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())

async def check_single_assignment(context, course_name, title, url, semaphore):
    async with semaphore:
        page = await context.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded")
            is_sub_en = await page.locator('text="Submitted for grading"').count() > 0
            is_sub_th = await page.locator('text="ส่งเพื่อให้ตรวจ"').count() > 0
            is_sub_class = await page.locator('.submissionstatussubmitted').count() > 0
            
            try:
                assign_id = url.split('id=')[1]
            except:
                assign_id = "0"

            return {
                "assign_id": assign_id,
                "course_name": course_name,
                "title": title,
                "url": url,
                "submitted": is_sub_en or is_sub_th or is_sub_class
            }
        finally:
            await page.close()

async def fetch_assignments_async(username, password, course_code):
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()

        try:
            await page.goto(LOGIN_URL)
            await page.fill('input[name="username"]', username)
            await page.fill('input[name="password"]', password)
            await page.click('button[type="submit"], input[type="submit"]')
            await page.wait_for_load_state("networkidle")

            if await page.locator('input[name="username"]').count() > 0:
                raise ValueError("Login ไม่สำเร็จ กรุณาตรวจสอบรหัสนักศึกษาและรหัสผ่าน")

            await page.goto(MY_COURSES_URL)
            await page.wait_for_load_state("networkidle")

            anchors = page.locator('a[href*="/course/view.php?id="]')
            count = await anchors.count()
            course_url, course_name = None, None
            for i in range(count):
                a = anchors.nth(i)
                name = normalize_space(await a.inner_text())
                if course_code.lower() in name.lower():
                    course_url = await a.get_attribute("href")
                    course_name = name
                    break

            if not course_url:
                raise ValueError(f"ไม่พบรหัสวิชา {course_code} ในระบบ")

            await page.goto(course_url)
            await page.wait_for_load_state("networkidle")

            assignments_info = []
            rows = page.locator('a[href*="/mod/assign/view.php?id="]')
            count = await rows.count()
            for i in range(count):
                link = rows.nth(i)
                title = normalize_space(await link.inner_text())
                url = await link.get_attribute("href")
                assignments_info.append({"title": title, "url": url})

            sem = asyncio.Semaphore(5)
            tasks = [check_single_assignment(context, course_name, info["title"], info["url"], sem) for info in assignments_info]
            items = await asyncio.gather(*tasks)
            
            return items
        finally:
            await browser.close()

# ==========================================
# 3. ส่วนสร้าง API (FastAPI)
# ==========================================
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

db = CSVDatabase()

class CheckRequest(BaseModel):
    student_id: str
    password: str
    course_code: str
    force_update: bool = False  # รับค่าจากหน้าเว็บว่าจะดึงใหม่หรือดึงจาก DB

@app.post("/api/check_assignments")
async def api_check_assignments(req: CheckRequest):
    try:
        # --- 1. เช็คจาก Database ก่อน (ถ้าไม่ได้ติ๊กบังคับอัปเดต) ---
        if not req.force_update:
            assignments = db.read_table("Assignment")
            submissions = db.read_table("Submission")
            
            course_assignments = [a for a in assignments if a["ID"] == req.course_code]
            
            if len(course_assignments) > 0:
                print(f"⚡ ดึงข้อมูลวิชา {req.course_code} จาก CSV Database (รวดเร็ว)")
                result_data = []
                for assign in course_assignments:
                    status = "ยังไม่ส่ง"
                    for sub in submissions:
                        if sub["Assign ID"] == assign["Assign ID"] and sub["Stu ID"] == req.student_id:
                            status = sub["Status"]
                            break
                    
                    result_data.append({
                        "assign_id": assign["Assign ID"],
                        "course_name": f"{req.course_code} (จากฐานข้อมูล)",
                        "title": assign["Description"],
                        "url": f"https://e-learning.hcu.ac.th/mod/assign/view.php?id={assign['Assign ID']}",
                        "submitted": True if status == "ส่งแล้ว" else False
                    })
                return {"success": True, "data": result_data, "source": "database"}

        # --- 2. ถ้าระบุให้บังคับอัปเดต หรือ ไม่มีข้อมูลใน DB ให้ดึงจากเว็บ ---
        print(f"🌐 กำลังดึงข้อมูลวิชา {req.course_code} ใหม่จากเว็บ E-Learning...")
        items = await fetch_assignments_async(req.student_id, req.password, req.course_code)
        
        subj_id = req.course_code 
        
        for item in items:
            db.upsert_assignment(item["assign_id"], item["title"], subj_id)
            status_text = "ส่งแล้ว" if item["submitted"] else "ยังไม่ส่ง"
            db.upsert_submission(item["assign_id"], req.student_id, status_text)
            
        return {"success": True, "data": items, "source": "website"}
        
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"เกิดข้อผิดพลาดที่เซิร์ฟเวอร์: {str(e)}")

if __name__ == "__main__":
    import uvicorn
    print("Starting API Server at http://localhost:8000")
    print("Press CTRL+C to quit")
    uvicorn.run(app, host="0.0.0.0", port=8000)