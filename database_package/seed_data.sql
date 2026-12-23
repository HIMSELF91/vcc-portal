-- VEER Computer Classes (VCC) - Default Seed Data
-- Note: Replace password_hash values via app.py registration or PBKDF2-SHA256 helper.

INSERT INTO subjects (id, name, description, sort_order) VALUES
('sub-prog', 'Programming', 'Python, C/C++, logic building & databases', 1),
('sub-design', 'Design', 'CorelDRAW, Photoshop, branding & print layouts', 2),
('sub-media', 'Media', 'Video editing, Reels production & motion titles', 3),
('sub-acct', 'Accounting', 'Tally Prime, GST billing & office spreadsheets', 4)
ON CONFLICT DO NOTHING;

INSERT INTO classes (id, title, category, batch, duration, description, image, sort_order) VALUES
('cls-py', 'Python & Logic Building', 'Programming', 'Morning 8:00 AM • Evening 5:30 PM', '3 Months', 'Core Python, functions, file handling, SQLite basics, and desktop mini-projects.', '/assets/cls-python.png', 1),
('cls-gd', 'Graphic Design (CorelDRAW & Photoshop)', 'Design', 'Morning 10:00 AM • Afternoon 3:00 PM', '3 Months', 'Posters, visiting cards, logos, print layouts, photo retouching, and social creatives.', '/assets/cls-design.png', 2),
('cls-ve', 'Video Editing & Reels Studio', 'Media', 'Afternoon 4:00 PM • Evening 7:00 PM', '2 Months', 'Timeline cuts, transitions, captions, motion titles, and promotional short-form Reels.', '/assets/cls-video.png', 3),
('cls-tally', 'Tally Prime, GST & Office Tools', 'Accounting', 'Morning 9:00 AM • Evening 6:30 PM', '3 Months', 'Voucher entries, GST billing, inventory reports, Excel formulas, and office workflows.', '/assets/cls-tally.png', 4)
ON CONFLICT DO NOTHING;

INSERT INTO labs (id, title, details, image, sort_order) VALUES
('lab-1', 'Lab 1 - Coding & Web Workstation', 'Dedicated systems for Python, HTML/CSS/JS, database practice, and project testing.', '/assets/lab-1.png', 1),
('lab-2', 'Lab 2 - Design & Video Editing Desk', 'Calibrated displays configured for CorelDRAW, Photoshop, and short-form video exports.', '/assets/lab-2.png', 2)
ON CONFLICT DO NOTHING;

INSERT INTO notices (id, date_label, tag, title, description, sort_order) VALUES
('not-1', '18 Dec', 'Admissions', 'New Python & SQLite Evening Batch', 'Practical lab batch starts at 5:30 PM with live desktop mini-projects.', 1),
('not-2', '22 Dec', 'Workshop', 'CorelDRAW & Photoshop Poster Workshop', 'Hands-on print design and visiting card layout session in Lab 2.', 2),
('not-3', '28 Dec', 'Assessment', 'Tally Prime GST Billing Practice Test', 'Weekend practical assessment covering ledgers, vouchers, and Excel exports.', 3)
ON CONFLICT DO NOTHING;

INSERT INTO videos (id, title, course, duration, note, video_url, thumbnail, sort_order) VALUES
('vid-1', 'Python Setup, Variables & Input/Output', 'Programming', '18 min', 'Install Python & run your first script in VS Code.', '', '/assets/thumb-vid-1.png', 1),
('vid-2', 'CorelDRAW Page Setup & Visiting Card Grid', 'Design', '22 min', 'Bleed margins, alignment guides, and print export.', '', '/assets/thumb-vid-2.png', 2),
('vid-3', 'Photoshop Background Cutout & Typography', 'Design', '20 min', 'Clean selection edges and crisp poster hierarchy.', '', '/assets/thumb-vid-3.png', 3),
('vid-4', 'Tally Prime Company Creation & GST Ledgers', 'Accounting', '24 min', 'Configure tax ledgers and verify invoice totals.', '', '/assets/thumb-vid-4.png', 4)
ON CONFLICT DO NOTHING;
