VEER COMPUTER CLASSES (VCC) - Final Full-Stack Website Package

Contents:
- app.py                  (Python Flask + SQLite backend)
- static/index.html       (Responsive institutional frontend, Poppins font, animations)
- static/assets/          (Circular VCC logo + 11 default PNG images & thumbnails)
- data/vcc_portal.db      (SQLite database with seeded VCC data)
- requirements.txt        (Flask + gunicorn)
- Procfile & render.yaml  (Ready for Render / Railway / VPS deployment)
- database_package/       (SQLite & PostgreSQL/Supabase schemas, seed SQL, .env.example)

Local Run:
  pip install -r requirements.txt
  python app.py
  Open http://127.0.0.1:5000

Default Login Credentials:
- Admin (Veer Sir): veersir@vcc.in / VeerSir@2026
- Demo Student 1:   rohan101 / Student@101
- Demo Student 2:   priya102 / Student@102
