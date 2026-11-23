import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta

os.environ["ACADEXA_SKIP_DB_INIT"] = "1"
import app as acadexa
import task_catalog


class SQLiteAdapter:
    def __init__(self, connection): self.connection=connection
    def execute(self, sql, params=None): return self.connection.execute(sql.replace(" FOR UPDATE", ""), params or ())
    def commit(self): return self.connection.commit()
    def rollback(self): return self.connection.rollback()
    def close(self): return self.connection.close()


class AcadexaExtensionTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.adapter=SQLiteAdapter(self.connection)
        acadexa.db = lambda: self.adapter
        acadexa.current_admin=lambda: {"id":99,"username":"admin","email":"admin@example.com","role":"admin"}
        acadexa.current_user=lambda: {"id":1,"role":"tutor","is_active":1,"is_approved":1,"whatsapp_verified":1,"created_at":datetime.now().isoformat(),"worker_id":"AB12345","premium_level":0,"loyalty_points":12,"star_rating":3,"email":"worker@example.com","full_name":"Worker One"}
        self.sent_emails=[]
        acadexa.send_email=lambda *args,**kwargs: (self.sent_emails.append(args) or (True,"sent"))
        acadexa.send_email_once=lambda *args,**kwargs: (True,"sent")
        acadexa.create_worker_notification=lambda *args,**kwargs: None
        acadexa.app.config["TESTING"]=True
        self.client=acadexa.app.test_client()
        self.upload_dir = tempfile.mkdtemp(prefix="acadexa_test_uploads_")
        acadexa.UPLOAD_DIR = self.upload_dir
        self.connection.executescript("""
        CREATE TABLE app_settings(setting_key TEXT PRIMARY KEY,setting_value TEXT NOT NULL);
        CREATE TABLE users(id INTEGER PRIMARY KEY,full_name TEXT,username TEXT,email TEXT,phone TEXT,country TEXT DEFAULT 'Kenya',role TEXT,created_at TEXT,is_active INTEGER DEFAULT 1,is_approved INTEGER DEFAULT 1,whatsapp_verified INTEGER DEFAULT 1,whatsapp_verified_at TEXT DEFAULT '',whatsapp_membership_confirmed INTEGER DEFAULT 0,whatsapp_admin_note TEXT DEFAULT '',telegram_user_id TEXT DEFAULT '',telegram_username TEXT DEFAULT '',telegram_linked_at TEXT DEFAULT '',worker_id TEXT DEFAULT '',premium_level INTEGER DEFAULT 0,loyalty_points INTEGER DEFAULT 12,star_rating INTEGER DEFAULT 3,selected_education_level TEXT DEFAULT 'High School');
        CREATE TABLE whatsapp_activation_codes(user_id INTEGER PRIMARY KEY,email_verified_at TEXT DEFAULT '',admin_code_issued_at TEXT DEFAULT '',admin_code_expires TEXT DEFAULT '',admin_code_encrypted TEXT DEFAULT '',used_at TEXT DEFAULT '');
        CREATE TABLE worker_education_levels(id INTEGER PRIMARY KEY AUTOINCREMENT,worker_id INTEGER,education_level TEXT,UNIQUE(worker_id,education_level));
        CREATE TABLE clients(id INTEGER PRIMARY KEY,name TEXT,email TEXT,country TEXT,phone TEXT,public_id TEXT,state TEXT DEFAULT '',institution TEXT DEFAULT '',education_level TEXT DEFAULT 'Secondary / High School',arrangement_amount REAL DEFAULT 0,notes TEXT DEFAULT '',is_active INTEGER NOT NULL DEFAULT 1,created_at TEXT DEFAULT '',updated_at TEXT DEFAULT '');
        CREATE TABLE assignments(id INTEGER PRIMARY KEY,title TEXT,description TEXT,country TEXT,region TEXT,locality TEXT,institution TEXT,education_level TEXT,subject TEXT,client_name TEXT,client_email TEXT,client_reference TEXT,client_price REAL,worker_price REAL,client_id INTEGER,created_at TEXT,is_open INTEGER DEFAULT 1,assigned_level INTEGER DEFAULT 0,deadline TEXT DEFAULT '',attachment_path TEXT DEFAULT '',created_by TEXT DEFAULT '',questions_json TEXT DEFAULT '[]',question_file_path TEXT DEFAULT '');
        CREATE TABLE assignment_claims(id INTEGER PRIMARY KEY,assignment_id INTEGER,worker_id INTEGER,status TEXT,submitted_at TEXT,claimed_at TEXT,completed_at TEXT,answers_json TEXT,submission_path TEXT,assigned_at TEXT DEFAULT '',started_at TEXT DEFAULT '',late_points_deducted INTEGER DEFAULT 0,submission_note TEXT DEFAULT '');
        CREATE TABLE assignment_archives(id INTEGER PRIMARY KEY AUTOINCREMENT,claim_id INTEGER UNIQUE,assignment_id INTEGER,assignment_reference TEXT,worker_id INTEGER,archived_at TEXT,snapshot_json TEXT);
        CREATE TABLE assignment_saves(id INTEGER PRIMARY KEY AUTOINCREMENT,assignment_id INTEGER,worker_id INTEGER,created_at TEXT,UNIQUE(assignment_id,worker_id));
        CREATE TABLE assignment_submission_versions(id INTEGER PRIMARY KEY AUTOINCREMENT,claim_id INTEGER,version_no INTEGER,worker_id INTEGER,assignment_id INTEGER,pdf_path TEXT,docx_path TEXT,uploaded_path TEXT,answers_json TEXT,created_at TEXT,UNIQUE(claim_id,version_no));
        CREATE TABLE client_confirmation_tokens(id INTEGER PRIMARY KEY AUTOINCREMENT,token_hash TEXT NOT NULL UNIQUE,claim_id INTEGER NOT NULL,client_email TEXT NOT NULL,expires_at TEXT NOT NULL,used_at TEXT DEFAULT '',created_at TEXT NOT NULL);
        CREATE TABLE tutor_balance_adjustments(id INTEGER PRIMARY KEY AUTOINCREMENT,tutor_id INTEGER,amount REAL,note TEXT,admin_username TEXT,created_at TEXT);
        CREATE TABLE assignment_earnings(id INTEGER PRIMARY KEY AUTOINCREMENT,assignment_id INTEGER,worker_id INTEGER,amount REAL,approved_amount REAL DEFAULT 0,status TEXT,billed_at TEXT,available_at TEXT,UNIQUE(assignment_id,worker_id));
        CREATE TABLE billing_batches(id INTEGER PRIMARY KEY AUTOINCREMENT,batch_ref TEXT UNIQUE,admin_id INTEGER,created_at TEXT,status TEXT,assignment_count INTEGER,client_count INTEGER,total_client_amount REAL,notes TEXT);
        CREATE TABLE billing_batch_items(id INTEGER PRIMARY KEY AUTOINCREMENT,batch_ref TEXT,billing_reference TEXT DEFAULT '',claim_id INTEGER,assignment_id INTEGER,worker_id INTEGER,client_email TEXT,client_amount REAL,worker_amount REAL,status TEXT,rejection_reason TEXT,created_at TEXT,UNIQUE(batch_ref,claim_id));
        CREATE TABLE audit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,admin_id INTEGER,admin_username TEXT,action TEXT,entity_type TEXT,entity_id TEXT,details TEXT,created_at TEXT);
        CREATE TABLE withdrawals(id INTEGER PRIMARY KEY,tutor_id INTEGER,amount REAL,status TEXT,payout_reference TEXT,processed_at TEXT,verified_at TEXT,admin_note TEXT,payment_details TEXT,created_at TEXT,exchange_rate REAL DEFAULT 130,kes_amount REAL DEFAULT 0);
        CREATE TABLE withdrawal_earning_allocations(id INTEGER PRIMARY KEY AUTOINCREMENT,withdrawal_id INTEGER,earning_id INTEGER,worker_id INTEGER,amount REAL,created_at TEXT,UNIQUE(withdrawal_id,earning_id));
        CREATE TABLE first_withdrawal_waivers(id INTEGER PRIMARY KEY AUTOINCREMENT,worker_id INTEGER UNIQUE,admin_id INTEGER,admin_username TEXT,reason TEXT,created_at TEXT);
        CREATE TABLE worker_assignment_slot_grants(id INTEGER PRIMARY KEY AUTOINCREMENT,worker_id INTEGER UNIQUE,extra_slots INTEGER NOT NULL DEFAULT 0,admin_id INTEGER,admin_username TEXT,updated_at TEXT);
        CREATE TABLE worker_loyalty_events(id INTEGER PRIMARY KEY AUTOINCREMENT,worker_id INTEGER,points_change INTEGER,balance_after INTEGER,reason TEXT,task_claim_id INTEGER,admin_id INTEGER,created_at TEXT);
        CREATE TABLE worker_level_codes(id INTEGER PRIMARY KEY AUTOINCREMENT,code_hash TEXT,level INTEGER,worker_id INTEGER,created_by INTEGER,created_at TEXT,expires_at TEXT,used_at TEXT DEFAULT '',revoked_at TEXT DEFAULT '');
        CREATE TABLE worker_level_history(id INTEGER PRIMARY KEY AUTOINCREMENT,worker_id INTEGER,from_level INTEGER,to_level INTEGER,points_awarded INTEGER,stars_awarded INTEGER,code_id INTEGER,created_at TEXT);
        CREATE TABLE worker_star_reviews(id INTEGER PRIMARY KEY AUTOINCREMENT,worker_id INTEGER,suggested_stars INTEGER,confirmed_stars INTEGER,loyalty_component INTEGER,punctuality_component INTEGER,status TEXT,admin_id INTEGER,created_at TEXT,confirmed_at TEXT);
        CREATE TABLE task_reminder_events(id INTEGER PRIMARY KEY AUTOINCREMENT,claim_id INTEGER,reminder_stage INTEGER,sent_at TEXT,UNIQUE(claim_id,reminder_stage));
        CREATE TABLE client_worker_action_log(id INTEGER PRIMARY KEY AUTOINCREMENT,client_id INTEGER,worker_id INTEGER,assignment_id INTEGER,admin_id INTEGER,action TEXT,details TEXT,created_at TEXT);
        CREATE TABLE task_repository(id INTEGER PRIMARY KEY AUTOINCREMENT,country TEXT,institution TEXT DEFAULT '',region TEXT DEFAULT '',education_level TEXT,required_premium_level INTEGER DEFAULT 0,subject TEXT,title TEXT,description TEXT,questions_json TEXT,attachment_path TEXT DEFAULT '',is_active INTEGER DEFAULT 1,created_by INTEGER,created_at TEXT,updated_at TEXT);
        CREATE TABLE prepared_assignment_batches(id INTEGER PRIMARY KEY AUTOINCREMENT,batch_ref TEXT UNIQUE,client_id INTEGER,admin_id INTEGER,status TEXT,created_at TEXT,updated_at TEXT);
        CREATE TABLE prepared_assignment_items(id INTEGER PRIMARY KEY AUTOINCREMENT,batch_id INTEGER,repository_task_id INTEGER,questions_override_json TEXT DEFAULT '',created_at TEXT,UNIQUE(batch_id,repository_task_id));
        CREATE TABLE allocation_batches(id INTEGER PRIMARY KEY AUTOINCREMENT,batch_ref TEXT UNIQUE,prepared_batch_id INTEGER,client_id INTEGER,worker_id INTEGER,admin_id INTEGER,assignment_count INTEGER DEFAULT 0,total_worker_pay REAL DEFAULT 0,created_at TEXT,notes TEXT);
        CREATE TABLE allocation_batch_items(id INTEGER PRIMARY KEY AUTOINCREMENT,batch_id INTEGER,assignment_id INTEGER UNIQUE,worker_price REAL,deadline TEXT,created_at TEXT);
        """)
        now = datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO app_settings(setting_key,setting_value) VALUES('withdrawal_enabled','0')")
        self.connection.execute("INSERT INTO users(id,full_name,username,email,phone,role,created_at,worker_id) VALUES(1,?,?,?,?,?,?, 'AB12345')", ("Worker One", "worker1", "worker@example.com", "0712345678", "tutor", now))
        self.connection.execute("INSERT INTO users(id,full_name,username,email,phone,role,created_at) VALUES(99,?,?,?,?,?,?)", ("Admin User", "admin", "admin@example.com", "", "admin", now))
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(1,?,?,?,?,?,?,?,?,?)", ("Client One", "client@example.com", "United States", "", "CL-000001", "California", "Los Angeles High School", 150, now))
        self.connection.execute("INSERT INTO whatsapp_activation_codes(user_id,email_verified_at,used_at) VALUES(1,?,?)",(now,now))
        self.connection.execute("INSERT INTO worker_education_levels(worker_id,education_level) VALUES(1,'High School')")
        self.connection.execute("INSERT INTO assignments(id,title,description,country,region,locality,institution,education_level,subject,client_name,client_email,client_reference,client_price,worker_price,client_id,created_at,is_open) VALUES(1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)", ("Math Research", "Description", "United States", "California", "Los Angeles County", "Los Angeles High School", "High School", "Mathematics", "Client One", "client@example.com", "REF-1", 100, 70, 1, now))
        self.connection.execute("INSERT INTO assignment_claims(id,assignment_id,worker_id,status,submitted_at,claimed_at,completed_at,answers_json,submission_path) VALUES(1,1,1,?,?,?,?,?,?)", ("completed", now, now, now, json.dumps({"Question 1": "Answer 1"}), ""))
        self.connection.commit()

    def tearDown(self):
        self.connection.close()


    def test_client_confirmation_token_table_is_created_in_test_database(self):
        row = self.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='client_confirmation_tokens'"
        ).fetchone()
        self.assertIsNotNone(row)
        columns = {column["name"] for column in self.connection.execute("PRAGMA table_info(client_confirmation_tokens)")}
        self.assertTrue({"token_hash", "claim_id", "client_email", "expires_at", "used_at", "created_at"}.issubset(columns))

    def test_client_first_preparation_uses_only_existing_database(self):
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(2,'Fresh Client','fresh@example.com','Kenya','','CL-000002','Nairobi','Demo School',100,?)",(datetime.now().isoformat(),))
        self.connection.commit()
        response=self.client.get("/admin/allocation/prepare")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"existing Acadexa database only",response.data)
        self.assertNotIn(b"Central question repository",response.data)
        self.assertNotIn(b"Upload a question file",response.data)
        self.assertIn(b"Unique client reference",response.data)

    def test_question_sheet_is_created_as_a_numbered_docx(self):
        client_row=self.connection.execute("SELECT * FROM clients WHERE id=1").fetchone()
        task={"subject":"Mathematics","institution":"Los Angeles High School","education_level":"High School","description":"Show all working."}
        path=acadexa.generate_assignment_question_file(42,client_row,task,[{"prompt":"Solve 2x + 4 = 10.","type":"long"},{"prompt":"Select the prime number.","type":"multiple_choice","options":["4","5","6"]}])
        full=os.path.join(self.upload_dir,path)
        self.assertTrue(os.path.isfile(full))
        from docx import Document
        doc=Document(full)
        text="\n".join(p.text for p in doc.paragraphs)
        self.assertIn("1. Solve 2x + 4 = 10.",text)
        self.assertIn("2. Select the prime number.",text)
        self.assertIn("CL-000001",text)

    def test_client_directory_hides_archived_profiles(self):
        self.connection.execute("INSERT INTO clients(id,name,email,country,public_id,is_active,created_at) VALUES(2,'Archived Client','archived@example.com','Kenya','CL-000002',0,?)",(datetime.now().isoformat(),))
        self.connection.commit()
        response=self.client.get("/admin/clients")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Client One",response.data)
        self.assertNotIn(b"Archived Client",response.data)

    def test_completed_archive_and_worker_payment_pages_render(self):
        acadexa.archive_completed_claim(1)
        archive=self.client.get("/admin/completed-assignments?premium_level=0")
        self.assertEqual(archive.status_code,200)
        self.assertIn(b"ACX-000001",archive.data)
        payments=self.client.get("/admin/worker-payments")
        self.assertEqual(payments.status_code,200)

    def test_admin_task_filters_accept_date_and_premium_level(self):
        response=self.client.get("/admin/assignments?status=open&premium_level=0&date_from=2026-01-01&date_to=2026-12-31&q=CL-000001")
        self.assertEqual(response.status_code,200)

    def test_legacy_admin_task_list_renders_with_allocate_controls(self):
        response=self.client.get("/admin/assignments")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Task management",response.data)

    def test_admin_client_worker_actions_page_renders(self):
        response=self.client.get("/admin/client-worker-actions")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Client",response.data)
        self.assertIn("Client–Worker Workspace".encode(),response.data)
        self.assertIn(b"Prepare and allocate tasks",response.data)

    def test_admin_confirms_calculated_star_rating(self):
        response=self.client.post("/admin/worker/1/confirm-stars",data={"stars":"5"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.connection.execute("SELECT star_rating FROM users WHERE id=1").fetchone()[0],5)
        review=self.connection.execute("SELECT suggested_stars,confirmed_stars,status FROM worker_star_reviews WHERE worker_id=1").fetchone()
        self.assertEqual(review["confirmed_stars"],5)
        self.assertEqual(review["status"],"confirmed")

    def test_help_desk_contact_setting_is_centralized(self):
        response=self.client.post("/admin/contact-settings",data={"contact_number":"+254712345678"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        value=self.connection.execute("SELECT setting_value FROM app_settings WHERE setting_key='help_desk_contact'").fetchone()[0]
        self.assertEqual(value,"+254712345678")

    def test_admin_issues_worker_bound_next_level_code(self):
        response=self.client.post("/admin/premium-level-code",data={"worker_id":"1","level":"1"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        row=self.connection.execute("SELECT worker_id,level,code_hash,expires_at FROM worker_level_codes ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((row["worker_id"],row["level"]),(1,1))
        self.assertTrue(row["expires_at"])
        self.assertTrue(row["code_hash"].startswith("scrypt:") or row["code_hash"].startswith("pbkdf2:"))

    def test_saved_activation_codes_can_be_sent_in_bulk(self):
        encrypted=acadexa._encrypt_activation_code("ABC123")
        self.connection.execute("UPDATE users SET whatsapp_membership_confirmed=1,telegram_user_id='123456',whatsapp_verified=0 WHERE id=1")
        self.connection.execute("UPDATE whatsapp_activation_codes SET email_verified_at=?,admin_code_issued_at='',admin_code_expires='',admin_code_encrypted='',used_at='' WHERE user_id=1",(datetime.now().isoformat(),))
        self.connection.execute("UPDATE whatsapp_activation_codes SET admin_code_encrypted=? WHERE user_id=1",(encrypted,))
        page=self.client.get("/admin/activation-codes/saved")
        self.assertEqual(page.status_code,200)
        self.assertNotIn(b"AB12345",page.data)
        response=self.client.post("/admin/activation-codes/send-bulk",data={"worker_ids":["1"]},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        row=self.connection.execute("SELECT admin_code_issued_at,admin_code_expires FROM whatsapp_activation_codes WHERE user_id=1").fetchone()
        self.assertTrue(row["admin_code_issued_at"])
        self.assertTrue(row["admin_code_expires"])
        self.assertEqual(len(self.sent_emails),1)
        sent_page=self.client.get("/admin/activation-codes/saved")
        self.assertIn(b"AB12345",sent_page.data)

    def test_global_search_and_client_directory_find_permanent_ids(self):
        global_search=self.client.get("/admin/search?q=AB12345")
        self.assertEqual(global_search.status_code,200)
        self.assertIn(b"AB12345",global_search.data)
        clients=self.client.get("/admin/clients?q=CL-000001")
        self.assertEqual(clients.status_code,200)
        self.assertIn(b"CL-000001",clients.data)

    def test_admin_can_search_activation_code_by_worker_id(self):
        response=self.client.get("/admin/activation-codes?worker_id=AB12345")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Worker One",response.data)
        self.assertIn(b"AB12345",response.data)

    def test_admin_can_open_premium_and_star_review_pages(self):
        self.assertEqual(self.client.get("/admin/premium-workers").status_code,200)
        self.assertEqual(self.client.get("/admin/worker-star-reviews").status_code,200)

    def test_initial_allocation_allows_worker_who_already_has_assignments(self):
        self.connection.execute("""INSERT INTO assignments(id,title,description,country,education_level,subject,client_name,client_email,
            client_price,worker_price,client_id,created_at,is_open,deadline) VALUES(2,'Legacy Task','Brief','United States','High School','Math',
            'Client One','client@example.com',100,70,1,?,0,'')""",(datetime.now().isoformat(),))
        deadline=(datetime.now()+timedelta(hours=7)).strftime("%Y-%m-%dT%H:%M")
        response=self.client.post("/admin/assignment/2/allocate",data={"worker_id":"1","assigned_level":"0","deadline":deadline},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        claim=self.connection.execute("SELECT worker_id,status FROM assignment_claims WHERE assignment_id=2").fetchone()
        self.assertIsNotNone(claim)
        self.assertEqual((claim["worker_id"],claim["status"]),(1,"claimed"))

    def test_worker_management_add_assignment_prefills_worker(self):
        response = self.client.get("/admin/client-worker-actions?worker_id=1")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Worker tasks", response.data)
        self.assertIn(b"Prepare and allocate tasks", response.data)


    def test_separate_task_repository_is_retired(self):
        response=self.client.post("/admin/task-repository",data={"country":"Canada","education_level":"High School","subject":"Biology","title":"Cell Biology Task","description":"Follow the provided rubric.","questions_json":"[]"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        self.assertIn("/admin/allocation/prepare",response.headers["Location"])
        self.assertIsNone(self.connection.execute("SELECT id FROM task_repository WHERE title='Cell Biology Task'").fetchone())

    def test_country_catalog_has_seven_titles_and_three_level_specific_questions(self):
        acadexa.ensure_country_task_catalog("Canada")
        for level,subjects in task_catalog.SUBJECTS_BY_LEVEL.items():
            for subject in subjects:
                rows=self.connection.execute("SELECT title,questions_json FROM task_repository WHERE country='Canada' AND education_level=? AND subject=? AND created_by IS NULL AND is_active=1",(level,subject)).fetchall()
                self.assertGreaterEqual(len(rows),7,(level,subject))
                for row in rows:
                    self.assertIn("Canada",row["title"])
                    questions=json.loads(row["questions_json"])
                    self.assertEqual(len(questions),3)
                    self.assertTrue(all(len(q["prompt"].strip())>20 for q in questions))
        stats={level:json.loads(self.connection.execute("SELECT questions_json FROM task_repository WHERE country='Canada' AND education_level=? AND subject='Statistics' AND is_active=1 ORDER BY id LIMIT 1",(level,)).fetchone()[0]) for level in ("College / Diploma","Undergraduate")}
        self.assertNotEqual([q["prompt"] for q in stats["College / Diploma"]],[q["prompt"] for q in stats["Undergraduate"]])

    def test_generic_assignment_wrapper_questions_are_not_accepted(self):
        generic=[{"prompt":"Complete this Statistics assignment at Graduate / Master's level using relevant examples from Canada. Answer each question clearly and support your reasoning."} for _ in range(3)]
        self.assertFalse(acadexa.is_answerable_task_question_set(generic))
        valid=[{"prompt":"Calculate the mean of 4, 6 and 8."},{"prompt":"Find the median of 3, 5 and 9."},{"prompt":"Find the range of 2, 7 and 11."}]
        self.assertTrue(acadexa.is_answerable_task_question_set(valid))

    def test_file_upload_source_is_rejected(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(2,'Fresh Client','fresh@example.com','Kenya','','CL-000002','Nairobi','Demo School',100,?)",(now,))
        self.connection.commit()
        response=self.client.post("/admin/allocation/prepare",data={
            "client_id":"2","question_source":"upload","upload_subject":"Mathematics",
            "upload_title":"Uploaded Algebra Task","upload_education_level":"High School",
            "upload_description":"Answer every numbered question and show your working."
        },follow_redirects=True)
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Tasks can only be selected from the existing Acadexa database",response.data)
        self.assertIsNone(self.connection.execute("SELECT id FROM task_repository WHERE title='Uploaded Algebra Task'").fetchone())
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM prepared_assignment_batches").fetchone()[0],0)

    def test_question_picker_filters_by_client_region(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(2,'Fresh Client','fresh@example.com','Kenya','','CL-000002','Nairobi','Demo School',100,?)",(now,))
        self.connection.execute("INSERT INTO task_repository(country,institution,region,education_level,subject,title,description,questions_json,is_active,created_by,created_at) VALUES('Kenya','Demo School','Nairobi','High School','Mathematics','Nairobi Question','Instructions',?,1,NULL,?)",(json.dumps([{"prompt":"Calculate the mean of 4, 6 and 8.","type":"long"},{"prompt":"Find the median of 3, 5 and 9.","type":"long"},{"prompt":"Find the range of 2, 7 and 11.","type":"long"}]),now))
        self.connection.execute("INSERT INTO task_repository(country,institution,region,education_level,subject,title,description,questions_json,is_active,created_by,created_at) VALUES('Kenya','Demo School','Kiambu','High School','Mathematics','Kiambu Question','Instructions',?,1,NULL,?)",(json.dumps([{"prompt":"Calculate the mean of 4, 6 and 8.","type":"long"},{"prompt":"Find the median of 3, 5 and 9.","type":"long"},{"prompt":"Find the range of 2, 7 and 11.","type":"long"}]),now))
        self.connection.commit()
        response=self.client.get("/admin/allocation/prepare")
        self.assertEqual(response.status_code,200)
        self.assertIn(b'data-region="Nairobi"',response.data)
        self.assertIn(b'data-region="Kiambu"',response.data)
        self.assertIn(b'norm(q.dataset.region)',response.data)

    def test_prepare_assignments_rejects_cross_country_repository_task(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(2,'Canadian Client','canada@example.com','Canada','','CL-000002','Ontario','Toronto University',200,?)",(now,))
        self.connection.execute("INSERT INTO task_repository(country,institution,education_level,subject,title,description,questions_json,is_active,created_at) VALUES('United States','US University','High School','Biology','US Biology Task','Instructions',?,1,?)",(json.dumps([{"prompt":"Describe the stages of mitosis.","type":"long"},{"prompt":"Explain the role of chromosomes in inheritance.","type":"long"},{"prompt":"State two differences between plant and animal cells.","type":"long"}]),now))
        response=self.client.post("/admin/allocation/prepare",data={"client_id":"2","question_source":"assignment_database","subject":"Biology","subject_title":"US Biology Task","selected_questions":["1:0","1:1","1:2"]},follow_redirects=False)
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM prepared_assignment_batches").fetchone()[0],0)

    def test_initial_worker_dropdown_shows_existing_assignment_count_and_keeps_worker_eligible(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(2,'Canadian Client','canada@example.com','Canada','','CL-000002','Ontario','Toronto University',200,?)",(now,))
        self.connection.execute("INSERT INTO users(id,full_name,username,email,phone,role,created_at,worker_id,selected_education_level) VALUES(2,'Worker Two','worker2','worker2@example.com','0711111111','tutor',?,'CD12345','High School')",(now,))
        self.connection.execute("INSERT INTO whatsapp_activation_codes(user_id,email_verified_at,used_at) VALUES(2,?,?)",(now,now))
        self.connection.execute("INSERT INTO worker_education_levels(worker_id,education_level) VALUES(2,'High School')")
        self.connection.execute("INSERT INTO task_repository(country,institution,education_level,subject,title,description,questions_json,is_active,created_at) VALUES('Canada','Toronto University','High School','Biology','Canadian Biology Task','Instructions',?,1,?)",(json.dumps([{"prompt":"Describe the stages of mitosis.","type":"long"},{"prompt":"Explain the role of chromosomes in inheritance.","type":"long"},{"prompt":"State two differences between plant and animal cells.","type":"long"}]),now))
        prep=self.client.post("/admin/allocation/prepare",data={"client_id":"2","question_source":"assignment_database","subject":"Biology","subject_title":"Canadian Biology Task","selected_questions":["1:0","1:1","1:2"]},follow_redirects=False)
        self.assertEqual(prep.status_code,302)
        batch_ref=self.connection.execute("SELECT batch_ref FROM prepared_assignment_batches ORDER BY id DESC LIMIT 1").fetchone()[0]
        page=self.client.get(f"/admin/allocation/prepared/{batch_ref}")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"CD12345",page.data)
        self.assertIn(b"AB12345",page.data)
        self.assertIn(b"1 assignment",page.data)

    def test_existing_client_can_receive_another_prepared_assignment(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO task_repository(country,institution,education_level,subject,title,description,questions_json,is_active,created_at) VALUES('United States','Los Angeles High School','High School','Mathematics','Second Client Task','Instructions',?,1,?)",(json.dumps([{"prompt":"Solve 2x + 5 = 17.","type":"long"},{"prompt":"Find the gradient of y = 3x + 4.","type":"long"},{"prompt":"Calculate the area of a triangle with base 8 cm and height 5 cm.","type":"long"}]),now))
        self.connection.commit()
        page=self.client.get("/admin/allocation/prepare")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"CL-000001",page.data)
        response=self.client.post("/admin/allocation/prepare",data={"client_id":"1","question_source":"assignment_database","subject":"Mathematics","subject_title":"Second Client Task","selected_questions":["1:0","1:1","1:2"]},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM prepared_assignment_batches WHERE client_id=1").fetchone()[0],1)

    def test_worker_without_required_premium_level_is_not_in_allocation_dropdown(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(2,'Canadian Client','canada@example.com','Canada','','CL-000002','Ontario','Toronto University',200,?)",(now,))
        self.connection.execute("INSERT INTO users(id,full_name,username,email,phone,role,created_at,worker_id,selected_education_level,premium_level) VALUES(2,'Worker Two','worker2','worker2@example.com','0711111111','tutor',?,'CD12345','High School',0)",(now,))
        self.connection.execute("INSERT INTO whatsapp_activation_codes(user_id,email_verified_at,used_at) VALUES(2,?,?)",(now,now))
        self.connection.execute("INSERT INTO worker_education_levels(worker_id,education_level) VALUES(2,'High School')")
        self.connection.execute("INSERT INTO task_repository(country,institution,education_level,required_premium_level,subject,title,description,questions_json,is_active,created_at) VALUES('Canada','Toronto University','High School',1,'Biology','Level One Task','Instructions',?,1,?)",(json.dumps([{"prompt":"Describe the stages of mitosis.","type":"long"},{"prompt":"Explain the role of chromosomes in inheritance.","type":"long"},{"prompt":"State two differences between plant and animal cells.","type":"long"}]),now))
        prep=self.client.post("/admin/allocation/prepare",data={"client_id":"2","question_source":"assignment_database","subject":"Biology","subject_title":"Level One Task","selected_questions":["1:0","1:1","1:2"]},follow_redirects=False)
        self.assertEqual(prep.status_code,302)
        batch_ref=self.connection.execute("SELECT batch_ref FROM prepared_assignment_batches ORDER BY id DESC LIMIT 1").fetchone()[0]
        page=self.client.get(f"/admin/allocation/prepared/{batch_ref}")
        self.assertEqual(page.status_code,200)
        self.assertNotIn(b"CD12345",page.data)
        self.assertIn(b"No worker meets all activation",page.data)

    def test_prepared_batch_allocates_multiple_repository_tasks_to_worker(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id,state,institution,arrangement_amount,created_at) VALUES(2,'Canadian Client','canada@example.com','Canada','','CL-000002','Ontario','Toronto University',200,?)",(now,))
        self.connection.execute("INSERT INTO users(id,full_name,username,email,phone,role,created_at,worker_id,selected_education_level) VALUES(2,'Worker Two','worker2','worker2@example.com','0711111111','tutor',?,'CD12345','High School')",(now,))
        self.connection.execute("INSERT INTO whatsapp_activation_codes(user_id,email_verified_at,used_at) VALUES(2,?,?)",(now,now))
        self.connection.execute("INSERT INTO worker_education_levels(worker_id,education_level) VALUES(2,'High School')")
        for title in ('Canadian Biology Task A','Canadian Biology Task B'):
            self.connection.execute("INSERT INTO task_repository(country,institution,education_level,subject,title,description,questions_json,is_active,created_at) VALUES('Canada','Toronto University','High School','Biology',?,'Instructions',?,1,?)",(title,json.dumps([{"prompt":"Describe the stages of mitosis.","type":"long"},{"prompt":"Explain the role of chromosomes in inheritance.","type":"long"},{"prompt":"State two differences between plant and animal cells.","type":"long"}]),now))
        prep=self.client.post("/admin/allocation/prepare",data={"client_id":"2","question_source":"assignment_database","subject":"Biology","selected_questions":["1:0","1:1","1:2","2:0","2:1","2:2"]},follow_redirects=False)
        self.assertEqual(prep.status_code,302)
        batch_ref=self.connection.execute("SELECT batch_ref FROM prepared_assignment_batches ORDER BY id DESC LIMIT 1").fetchone()[0]
        allocation_url=f"/admin/allocation/prepared/{batch_ref}"
        page=self.client.get(allocation_url)
        self.assertEqual(page.status_code,200)
        deadline=(datetime.now()+timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        response=self.client.post(allocation_url,data={"worker_id":"2","worker_price_1":"70","deadline_1":deadline,"worker_price_2":"80","deadline_2":deadline},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM assignment_claims WHERE worker_id=2").fetchone()[0],2)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM allocation_batch_items").fetchone()[0],2)
        question_files=self.connection.execute("SELECT question_file_path,questions_json FROM assignments WHERE client_id=2 ORDER BY id").fetchall()
        self.assertEqual(len(question_files),2)
        for question_file in question_files:
            self.assertTrue(question_file["question_file_path"].endswith(".docx"))
            self.assertTrue(os.path.isfile(os.path.join(self.upload_dir,question_file["question_file_path"])))
            self.assertIn("mitosis",question_file["questions_json"])
        duplicate=self.client.post(allocation_url,data={"worker_id":"2","worker_price_1":"70","deadline_1":deadline,"worker_price_2":"80","deadline_2":deadline},follow_redirects=False)
        self.assertEqual(duplicate.status_code,302)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM assignment_claims WHERE worker_id=2").fetchone()[0],2)
        batch_ref=self.connection.execute("SELECT batch_ref FROM allocation_batches").fetchone()[0]
        self.connection.execute("INSERT INTO task_repository(country,institution,education_level,subject,title,description,questions_json,is_active,created_at) VALUES('Canada','Toronto University','High School','Biology','Canadian Physics Task','Instructions',?,1,?)",(json.dumps([{"prompt":"Calculate the acceleration of a 2 kg object under a 10 N resultant force.","type":"long"},{"prompt":"Calculate the kinetic energy of a 3 kg object moving at 4 m/s.","type":"long"},{"prompt":"State the relationship between voltage, current and resistance.","type":"long"}]),now))
        added_task_id=self.connection.execute("SELECT id FROM task_repository WHERE title='Canadian Physics Task' ORDER BY id DESC LIMIT 1").fetchone()[0]
        add_deadline=(datetime.now()+timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        add_response=self.client.post(f"/admin/allocation/batches/{batch_ref}/add",data={"repository_task_ids":[str(added_task_id)],f"worker_price_{added_task_id}":"90",f"deadline_{added_task_id}":add_deadline},follow_redirects=False)
        self.assertEqual(add_response.status_code,302)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM allocation_batch_items").fetchone()[0],3)
        self.assertEqual(self.connection.execute("SELECT assignment_count FROM allocation_batches WHERE batch_ref=?",(batch_ref,)).fetchone()[0],3)
        added_sheet=self.connection.execute("SELECT question_file_path FROM assignments WHERE title='Canadian Physics Task'").fetchone()[0]
        self.assertTrue(added_sheet.endswith(".docx"))
        self.assertTrue(os.path.isfile(os.path.join(self.upload_dir,added_sheet)))


    def test_saved_unallocated_assignment_can_be_allocated_by_admin_to_existing_worker(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO assignments(id,title,description,country,region,locality,institution,education_level,subject,client_name,client_email,client_reference,client_price,worker_price,client_id,created_at,is_open,deadline,questions_json) VALUES(2,'Saved Task','Complete the saved task','United States','','','Los Angeles High School','High School','Mathematics','Client One','client@example.com','REF-2',100,70,1,?,1,?,?)",
            (now,(datetime.now()+timedelta(days=2)).strftime('%Y-%m-%dT%H:%M'),json.dumps([{"prompt":"Solve the saved question","type":"long"}])))
        self.connection.commit()
        page=self.client.get('/admin/assignment/2/edit')
        self.assertEqual(page.status_code,200)
        self.assertIn(b'Allocate this saved assignment',page.data)
        self.assertIn(b'Worker One',page.data)
        self.assertIn(b'1 assignment(s)',page.data)
        deadline=(datetime.now()+timedelta(days=3)).strftime('%Y-%m-%dT%H:%M')
        response=self.client.post('/admin/assignment/2/allocate',data={"worker_id":"1","deadline":deadline,"assigned_level":"0"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        claim=self.connection.execute("SELECT worker_id,status FROM assignment_claims WHERE assignment_id=2").fetchone()
        self.assertIsNotNone(claim)
        self.assertEqual(claim['worker_id'],1)
        self.assertEqual(claim['status'],'claimed')
        self.assertEqual(self.connection.execute("SELECT is_open FROM assignments WHERE id=2").fetchone()[0],0)

    def test_assignment_limit_state_is_unlimited(self):
        for task_id in range(20, 25):
            self.connection.execute("INSERT INTO assignment_claims(id,assignment_id,worker_id,status) VALUES(?,?,1,'claimed')", (task_id, task_id))
        state = acadexa.assignment_limit_state(1)
        self.assertFalse(state["active_locked"])
        self.assertIsNone(state["active_limit"])
        self.assertEqual(state["active_count"], 5)

    def test_worker_and_client_ids_are_permanent_format(self):
        self.connection.execute("UPDATE users SET worker_id='' WHERE id=1")
        worker_code=acadexa.ensure_worker_identity(1)
        self.assertRegex(worker_code,r"^[A-Z]{2}[0-9]{5}$")
        self.connection.execute("INSERT INTO clients(id,name,email,country,phone,public_id) VALUES(2,'Client Two','two@example.com','Kenya','','')")
        client_code=acadexa.ensure_client_public_id(2)
        self.assertEqual(client_code,"CL-000002")

    def test_legacy_direct_allocation_allows_worker_with_existing_assignment(self):
        deadline=(datetime.now()+timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        response=self.client.post("/admin/client-worker-actions/allocate",data={
            "client_id":"1","worker_id":"1","assigned_level":"0","title":"New Client Task",
            "description":"Please complete the brief.","country":"United States","education_level":"High School",
            "subject":"Mathematics","client_price":"100","worker_price":"70","deadline":deadline
        },follow_redirects=False)
        self.assertEqual(response.status_code,302)
        task=self.connection.execute("SELECT id FROM assignments WHERE title='New Client Task'").fetchone()
        self.assertIsNotNone(task)
        claim=self.connection.execute("SELECT worker_id,status FROM assignment_claims WHERE assignment_id=?",(task["id"],)).fetchone()
        self.assertEqual((claim["worker_id"],claim["status"]),(1,"claimed"))

    def test_my_tasks_empty_state_and_profile_upgrade_links(self):
        self.connection.execute("DELETE FROM assignment_claims WHERE worker_id=1")
        response=self.client.get("/my-tasks")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"No assigned tasks yet.",response.data)
        self.assertIn(b"Please keep your profile updated and check back later.",response.data)
        self.assertIn(b"Upgrade",response.data)
        self.assertIn(b"My Profile",response.data)
        self.assertNotIn(b"Star rating",response.data)

    def test_upgrade_page_offers_only_next_level_code_entry(self):
        response=self.client.get("/upgrade")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Unlock Level 1",response.data)
        self.assertIn(b'name="code"',response.data)
        self.assertNotIn(b"Unlock Level 2",response.data)

    def test_worker_my_tasks_page_renders_without_public_catalogue(self):
        response=self.client.get("/my-tasks")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"My Tasks",response.data)
        catalogue=self.client.get("/browse")
        self.assertEqual(catalogue.status_code,302)
        self.assertIn("/my-tasks",catalogue.location)

    def test_archive_is_unique_and_contains_historical_parties(self):
        self.assertTrue(acadexa.archive_completed_claim(1))
        self.assertTrue(acadexa.archive_completed_claim(1))
        rows = self.connection.execute("SELECT * FROM assignment_archives").fetchall()
        self.assertEqual(len(rows), 1)
        snapshot = json.loads(rows[0]["snapshot_json"])
        self.assertEqual(snapshot["assignment_reference"], "ACX-000001")
        self.assertEqual(snapshot["worker_name"], "Worker One")
        self.assertEqual(snapshot["client_record"]["email"], "client@example.com")

    def test_submission_versions_generate_separate_pdf_and_docx(self):
        first = acadexa.save_submission_documents(1, 1, 1, {"Question 1": "First answer"})
        second = acadexa.save_submission_documents(1, 1, 1, {"Question 1": "Revised answer"})
        self.assertEqual((first, second), (1, 2))
        versions = self.connection.execute("SELECT * FROM assignment_submission_versions ORDER BY version_no").fetchall()
        self.assertEqual(len(versions), 2)
        for version in versions:
            self.assertTrue(os.path.isfile(os.path.join(self.upload_dir, version["pdf_path"])))
            self.assertTrue(os.path.isfile(os.path.join(self.upload_dir, version["docx_path"])))
            self.assertIn("assignment_answers/ACX-000001", version["pdf_path"])

    def test_paid_withdrawal_allocates_only_approved_earnings(self):
        self.connection.execute("INSERT INTO assignment_earnings VALUES(1,1,1,70,40,'pending',?,NULL)", (datetime.now().isoformat(),))
        self.connection.execute("INSERT INTO withdrawals(id,tutor_id,amount,status,payout_reference,processed_at) VALUES(1,1,25,'paid','MPESA123',?)", (datetime.now().isoformat(),))
        acadexa.allocate_paid_withdrawal(1, 1, 25)
        amount = self.connection.execute("SELECT COALESCE(SUM(amount),0) FROM withdrawal_earning_allocations").fetchone()[0]
        self.assertEqual(amount, 25)
        self.connection.execute("INSERT INTO withdrawals(id,tutor_id,amount,status,payout_reference,processed_at) VALUES(2,1,30,'paid','MPESA124',?)", (datetime.now().isoformat(),))
        acadexa.allocate_paid_withdrawal(2, 1, 30)
        total = self.connection.execute("SELECT COALESCE(SUM(amount),0) FROM withdrawal_earning_allocations").fetchone()[0]
        self.assertEqual(total, 40)

    def test_first_withdrawal_unlocks_after_ten_complete_days(self):
        state_9 = acadexa.worker_first_withdrawal_state({"id": 1, "created_at": (datetime.now()-timedelta(days=9)).isoformat()})
        state_10 = acadexa.worker_first_withdrawal_state({"id": 1, "created_at": (datetime.now()-timedelta(days=10, seconds=1)).isoformat()})
        self.assertFalse(state_9["eligible"])
        self.assertTrue(state_10["eligible"])

    def test_bulk_well_done_archives_and_bills_each_selected_task(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("""INSERT INTO assignments(id,title,description,country,education_level,subject,client_name,client_email,
            client_price,worker_price,client_id,created_at,is_open,deadline) VALUES(2,'Bulk Task','Brief','Kenya','High School','Math',
            'Client One','client@example.com',150,90,1,?,0,'')""",(now,))
        self.connection.execute("""INSERT INTO assignment_claims(id,assignment_id,worker_id,status,submitted_at,claimed_at,completed_at,answers_json,submission_path)
            VALUES(2,2,1,'submitted',?,?,?,'{}','')""",(now,now,''))
        response=self.client.post("/admin/submissions/mark-well-done-bulk",data={"claim_ids":["2"]},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        claim=self.connection.execute("SELECT status FROM assignment_claims WHERE id=2").fetchone()[0]
        earning=self.connection.execute("SELECT amount,status FROM assignment_earnings WHERE assignment_id=2 AND worker_id=1").fetchone()
        billing=self.connection.execute("SELECT billing_reference,status FROM billing_batch_items WHERE claim_id=2").fetchone()
        self.assertEqual(claim,"completed")
        self.assertEqual((float(earning["amount"]),earning["status"]),(90.0,"pending"))
        self.assertTrue(billing["billing_reference"].startswith("ACX-BILL-"))
        self.assertEqual(billing["status"],"billed")

    def test_admin_completion_archives_submitted_assignment(self):
        self.connection.execute("UPDATE assignment_claims SET status='submitted' WHERE id=1")
        response=self.client.post("/admin/submission/1/complete",follow_redirects=False)
        self.assertEqual(response.status_code,302)
        claim=self.connection.execute("SELECT status FROM assignment_claims WHERE id=1").fetchone()
        archived=self.connection.execute("SELECT COUNT(*) FROM assignment_archives WHERE claim_id=1").fetchone()[0]
        is_open=self.connection.execute("SELECT is_open FROM assignments WHERE id=1").fetchone()[0]
        self.assertEqual(claim["status"],"completed")
        self.assertEqual(archived,1)
        self.assertEqual(is_open,0)
        earning=self.connection.execute("SELECT amount,status FROM assignment_earnings WHERE assignment_id=1 AND worker_id=1").fetchone()
        billing=self.connection.execute("SELECT billing_reference,batch_ref FROM billing_batch_items WHERE claim_id=1").fetchone()
        self.assertEqual(float(earning["amount"]),70.0)
        self.assertEqual(earning["status"],"pending")
        self.assertTrue(billing["billing_reference"].startswith("ACX-BILL-"))

    def test_bulk_billing_uses_worker_payable_and_is_idempotent(self):
        self.connection.execute("UPDATE assignment_claims SET status='completed' WHERE id=1")
        acadexa.archive_completed_claim(1)
        response=self.client.post("/admin/billing/bulk",data={"claim_ids":["1"]},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        earning=self.connection.execute("SELECT amount,status FROM assignment_earnings WHERE assignment_id=1 AND worker_id=1").fetchone()
        batch=self.connection.execute("SELECT assignment_count,client_count,total_client_amount FROM billing_batches WHERE status='processed'").fetchone()
        self.assertEqual(float(earning["amount"]),70.0)
        self.assertEqual(earning["status"],"pending")
        self.assertEqual(batch["assignment_count"],1)
        self.assertEqual(batch["client_count"],1)
        self.assertEqual(float(batch["total_client_amount"]),100.0)
        billing_ref=self.connection.execute("SELECT billing_reference FROM billing_batch_items WHERE claim_id=1").fetchone()[0]
        self.assertTrue(billing_ref.startswith("ACX-BILL-"))
        self.client.post("/admin/billing/bulk",data={"claim_ids":["1"]},follow_redirects=False)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM assignment_earnings").fetchone()[0],1)

    def test_billing_rejection_creates_no_worker_earning(self):
        self.connection.execute("UPDATE assignment_claims SET status='completed' WHERE id=1")
        acadexa.archive_completed_claim(1)
        response=self.client.post("/admin/billing/reject",data={"claim_id":"1","reason":"Client requested correction"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM assignment_earnings").fetchone()[0],0)
        rejected=self.connection.execute("SELECT status,rejection_reason FROM billing_batch_items WHERE claim_id=1").fetchone()
        self.assertEqual(rejected["status"],"rejected")
        self.assertEqual(rejected["rejection_reason"],"Client requested correction")

    def test_worker_payment_approval_supports_partial_amounts(self):
        self.connection.execute("INSERT INTO assignment_earnings(assignment_id,worker_id,amount,approved_amount,status,billed_at) VALUES(1,1,70,0,'pending',?)", (datetime.now().isoformat(),))
        first=self.client.post("/admin/earnings/approve-bulk",data={"earning_ids":["1"],"approval_amount_1":"25"},follow_redirects=False)
        self.assertEqual(first.status_code,302)
        row=self.connection.execute("SELECT amount,approved_amount,status FROM assignment_earnings WHERE id=1").fetchone()
        self.assertEqual(float(row["approved_amount"]),25.0)
        self.assertEqual(row["status"],"pending")
        second=self.client.post("/admin/earnings/approve-bulk",data={"earning_ids":["1"],"approval_amount_1":"45"},follow_redirects=False)
        self.assertEqual(second.status_code,302)
        row=self.connection.execute("SELECT amount,approved_amount,status FROM assignment_earnings WHERE id=1").fetchone()
        self.assertEqual(float(row["approved_amount"]),70.0)
        self.assertEqual(row["status"],"available")

    def test_bulk_withdrawal_approval_is_not_marked_paid_until_individual_reference(self):
        self.connection.execute("INSERT INTO assignment_earnings(assignment_id,worker_id,amount,approved_amount,status,billed_at) VALUES(1,1,70,70,'available',?)", (datetime.now().isoformat(),))
        now=datetime.now().isoformat()
        self.connection.execute("INSERT INTO withdrawals(id,tutor_id,amount,status,verified_at,created_at) VALUES(1,1,25,'pending',?,?)",(now,now))
        response=self.client.post("/admin/withdrawals/approve-bulk",data={"withdrawal_ids":["1"],"payout_reference":"BATCH-01"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        status=self.connection.execute("SELECT status FROM withdrawals WHERE id=1").fetchone()[0]
        self.assertEqual(status,"processing")
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM withdrawal_earning_allocations").fetchone()[0],0)
        paid=self.client.post("/admin/withdrawal/1",data={"action":"paid","payout_reference":"MPESA-123","admin_note":"Transfer confirmed"},follow_redirects=False)
        self.assertEqual(paid.status_code,302)
        row=self.connection.execute("SELECT status,payout_reference FROM withdrawals WHERE id=1").fetchone()
        self.assertEqual(row["status"],"paid")
        self.assertEqual(row["payout_reference"],"MPESA-123")
        self.assertEqual(float(self.connection.execute("SELECT SUM(amount) FROM withdrawal_earning_allocations").fetchone()[0]),25.0)

    def test_saved_task_bookmark_feature_is_retired(self):
        now=datetime.now().isoformat(timespec="seconds")
        self.connection.execute("INSERT INTO assignments(id,title,is_open) VALUES(2,'Legacy task',1)")
        response=self.client.post("/assignments/save/2",follow_redirects=False)
        self.assertEqual(response.status_code,302)
        self.assertIn("/my-tasks",response.location)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM assignment_saves WHERE worker_id=1").fetchone()[0],0)

    def test_submission_limit_is_removed(self):
        now=datetime.now().isoformat(timespec="seconds")
        for version in range(1,4):
            self.connection.execute("INSERT INTO assignment_submission_versions(claim_id,version_no,worker_id,assignment_id,pdf_path,docx_path,uploaded_path,answers_json,created_at) VALUES(1,? ,1,1,'','','','{}',?)",(version,now))
        state=acadexa.assignment_limit_state(1)
        self.assertFalse(state["locked"])
        self.assertEqual(state["count"],3)

    def test_failed_withdrawal_releases_funds_without_payment_allocation(self):
        self.connection.execute("INSERT INTO assignment_earnings(assignment_id,worker_id,amount,approved_amount,status,billed_at) VALUES(1,1,70,70,'available',?)", (datetime.now().isoformat(),))
        now=datetime.now().isoformat()
        self.connection.execute("INSERT INTO withdrawals(id,tutor_id,amount,status,verified_at,created_at) VALUES(1,1,25,'processing',?,?)",(now,now))
        response=self.client.post("/admin/withdrawal/1",data={"action":"failed","admin_note":"M-Pesa transaction failed","payout_reference":"FAILED-REF"},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        row=self.connection.execute("SELECT status,admin_note,payout_reference FROM withdrawals WHERE id=1").fetchone()
        self.assertEqual(row["status"],"failed")
        self.assertEqual(row["admin_note"],"M-Pesa transaction failed")
        self.assertEqual(row["payout_reference"],"FAILED-REF")
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM withdrawal_earning_allocations").fetchone()[0],0)

    def test_deadline_reminders_fire_at_half_and_three_quarters_once(self):
        now=datetime.now()
        started=(now-timedelta(hours=3,minutes=31)).isoformat(timespec="seconds")
        deadline=(now+timedelta(hours=3,minutes=29)).isoformat(timespec="seconds")
        self.connection.execute("""INSERT INTO assignments(id,title,description,country,education_level,subject,client_name,client_email,
            client_price,worker_price,client_id,created_at,is_open,deadline) VALUES(2,'Reminder Task','Brief','Kenya','High School','Math',
            'Client One','client@example.com',100,70,1,?,0,?)""",(now.isoformat(),deadline))
        self.connection.execute("""INSERT INTO assignment_claims(id,assignment_id,worker_id,status,claimed_at,assigned_at,answers_json)
            VALUES(2,2,1,'claimed',?,?,'{}')""",(started,started))
        acadexa.run_notification_jobs()
        events=self.connection.execute("SELECT reminder_stage FROM task_reminder_events WHERE claim_id=2 ORDER BY reminder_stage").fetchall()
        self.assertEqual([r["reminder_stage"] for r in events],[1])
        acadexa.run_notification_jobs()
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM task_reminder_events WHERE claim_id=2").fetchone()[0],1)
        started=(now-timedelta(hours=5,minutes=16)).isoformat(timespec="seconds")
        deadline=(now+timedelta(hours=1,minutes=44)).isoformat(timespec="seconds")
        self.connection.execute("UPDATE assignment_claims SET assigned_at=?,claimed_at=? WHERE id=2",(started,started))
        self.connection.execute("UPDATE assignments SET deadline=? WHERE id=2",(deadline,))
        acadexa.run_notification_jobs()
        events=self.connection.execute("SELECT reminder_stage FROM task_reminder_events WHERE claim_id=2 ORDER BY reminder_stage").fetchall()
        self.assertEqual([r["reminder_stage"] for r in events],[1,2])

    def test_late_task_submission_deducts_two_loyalty_points_once(self):
        deadline=(datetime.now()-timedelta(hours=1)).isoformat(timespec="seconds")
        self.connection.execute("""INSERT INTO assignments(id,title,description,country,education_level,subject,client_name,client_email,
            client_price,worker_price,client_id,created_at,is_open,deadline) VALUES(2,'Late Task','Brief','Kenya','High School','Math',
            'Client One','client@example.com',100,70,1,?,0,?)""",(datetime.now().isoformat(),deadline))
        self.connection.execute("""INSERT INTO assignment_claims(id,assignment_id,worker_id,status,claimed_at,assigned_at,answers_json,late_points_deducted)
            VALUES(2,2,1,'claimed',?,?, '{}',0)""",(datetime.now().isoformat(),datetime.now().isoformat()))
        original=acadexa.save_submission_documents
        acadexa.save_submission_documents=lambda *args,**kwargs: 1
        try:
            response=self.client.post("/assignment/2/submit",data={"answer_0":"Completed answer"},follow_redirects=False)
            self.assertEqual(response.status_code,302)
            worker=self.connection.execute("SELECT loyalty_points FROM users WHERE id=1").fetchone()[0]
            self.assertEqual(worker,10)
            deducted=self.connection.execute("SELECT late_points_deducted,status FROM assignment_claims WHERE id=2").fetchone()
            self.assertEqual((deducted["late_points_deducted"],deducted["status"]),(1,"submitted"))
            self.connection.execute("UPDATE assignment_claims SET status='claimed' WHERE id=2")
            self.client.post("/assignment/2/submit",data={"answer_0":"Revised answer"},follow_redirects=False)
            worker=self.connection.execute("SELECT loyalty_points FROM users WHERE id=1").fetchone()[0]
            self.assertEqual(worker,10)
            self.assertEqual(len(self.sent_emails),0,"Task submission must not send an email.")
        finally:
            acadexa.save_submission_documents=original

    def test_loyalty_points_are_capped_at_one_hundred(self):
        self.connection.execute("UPDATE users SET loyalty_points=98 WHERE id=1")
        balance=acadexa.loyalty_adjustment(1,4,"Test level upgrade")
        self.assertEqual(balance,100)
        event=self.connection.execute("SELECT points_change,balance_after FROM worker_loyalty_events ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((event["points_change"],event["balance_after"]),(2,100))

    def test_level_upgrade_adds_four_points_and_one_star_once(self):
        code="LEVELONE123"
        self.connection.execute("INSERT INTO worker_level_codes(code_hash,level,worker_id,created_by,created_at,expires_at,used_at,revoked_at) VALUES(?,1,1,99,?,'','', '')",
            (acadexa.generate_password_hash(code),datetime.now().isoformat()))
        response=self.client.post("/premium-levels/unlock",data={"code":code},follow_redirects=False)
        self.assertEqual(response.status_code,302)
        worker=self.connection.execute("SELECT premium_level,loyalty_points,star_rating FROM users WHERE id=1").fetchone()
        self.assertEqual((worker["premium_level"],worker["loyalty_points"],worker["star_rating"]),(1,16,4))
        used=self.connection.execute("SELECT used_at FROM worker_level_codes").fetchone()[0]
        self.assertTrue(used)

    def test_assignment_reference_is_stable(self):
        self.assertEqual(acadexa.assignment_reference(42), "ACX-000042")


if __name__ == "__main__":
    unittest.main()
