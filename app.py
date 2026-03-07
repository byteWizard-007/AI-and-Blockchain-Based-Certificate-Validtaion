import os
import hashlib
import uuid
import csv
import json
from io import StringIO
from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file, jsonify, make_response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from flask_mail import Mail, Message
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from database import get_db_connection
from blockchain import Blockchain
from ai_module import analyze_certificate
from utils import generate_qr_code, generate_pdf_report, generate_pdf_table

app = Flask(__name__)
app.secret_key = 'super_secret_key_for_final_year_project'

# Mail Config
app.config['MAIL_SERVER'] = 'smtp.gmail.com'
app.config['MAIL_PORT'] = 587
app.config['MAIL_USE_TLS'] = True
app.config['MAIL_USERNAME'] = 'your_email@gmail.com' # Configure before production
app.config['MAIL_PASSWORD'] = 'your_app_password'    
app.config['MAIL_DEFAULT_SENDER'] = 'no-reply@certivalidate.com'
mail = Mail(app)

# Rate Limiter Config
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["200 per day", "50 per hour"],
    storage_uri="memory://"
)

# Directories configuration
UPLOAD_FOLDER = 'static/uploads'
QR_FOLDER = 'static/qrcodes'
REPORTS_FOLDER = 'static/reports'

for folder in [UPLOAD_FOLDER, QR_FOLDER, REPORTS_FOLDER]:
    os.makedirs(folder, exist_ok=True)

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# Initialize the Local Blockchain
blockchain = Blockchain()

def hash_file(filepath):
    """Calculates SHA-256 hash of a file."""
    hasher = hashlib.sha256()
    with open(filepath, 'rb') as f:
        buf = f.read()
        hasher.update(buf)
    return hasher.hexdigest()

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        name = request.form['name']
        email = request.form['email']
        password = request.form['password']
        role = request.form.get('role', 'verifier')
        
        hashed_password = generate_password_hash(password)
        verification_token = str(uuid.uuid4())
        
        conn = get_db_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("INSERT INTO users (name, email, password, role, is_verified, verification_token) VALUES (?, ?, ?, ?, ?, ?)",
                           (name, email, hashed_password, role, 0, verification_token))
            conn.commit()
            
            # Send Email
            msg = Message("Confirm your CertiValidate Account", recipients=[email])
            confirm_url = request.url_root.rstrip('/') + url_for('confirm_email', token=verification_token)
            msg.body = f"Welcome {name}!\n\nPlease confirm your email address to activate your account by clicking the following link:\n{confirm_url}\n\nThank you!"
            
            def send_async_email(app, msg):
                with app.app_context():
                    try:
                        mail.send(msg)
                    except Exception as e:
                        print("Background mail error:", e)
                        
            import threading
            threading.Thread(target=send_async_email, args=(app, msg)).start()
            
            flash('Registration successful! Please check your email to verify your account.', 'success')
            return redirect(url_for('login'))
        except Exception as e:
            flash('Registration failed: Email already exists or invalid data.', 'error')
        finally:
            conn.close()
    return render_template('register.html')

@app.route('/confirm_email/<token>')
def confirm_email(token):
    conn = get_db_connection()
    cursor = conn.cursor()
    user = cursor.execute("SELECT * FROM users WHERE verification_token = ?", (token,)).fetchone()
    
    if user:
        if user['is_verified']:
            flash('Account already verified. Please login.', 'info')
        else:
            cursor.execute("UPDATE users SET is_verified = 1 WHERE id = ?", (user['id'],))
            conn.commit()
            flash('You have confirmed your account! Please login.', 'success')
    else:
        flash('The confirmation link is invalid or has expired.', 'error')
        
    conn.close()
    return redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
@limiter.limit("5 per minute")
def login():
    if request.method == 'POST':
        email = request.form['email']
        password = request.form['password']
        
        conn = get_db_connection()
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        conn.close()
        
        if user and check_password_hash(user['password'], password):
            if not user['is_verified']:
                flash('Notice: Your email is unverified. In a production environment, you would need to confirm it.', 'warning')
                
            session['user_id'] = user['id']
            session['user_name'] = user['name']
            session['user_role'] = user['role']
            flash('Welcome back to the Dashboard!', 'success')
            return redirect(url_for('dashboard'))
        else:
            flash('Invalid email or password.', 'error')
            
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('Logged out successfully.', 'info')
    return redirect(url_for('login'))

@app.route('/dashboard')
def dashboard():
    if 'user_id' not in session:
        flash('Please login to access dashboard', 'warning')
        return redirect(url_for('login'))
        
    conn = get_db_connection()
    users_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    certs_count = conn.execute("SELECT COUNT(*) FROM certificates").fetchone()[0]
    
    avg_score_row = conn.execute("SELECT AVG(authenticity_score) FROM certificates").fetchone()[0]
    avg_score = round(avg_score_row, 2) if avg_score_row else 0
    
    recent_activity = conn.execute('''
        SELECT v.*, c.register_number 
        FROM verification_logs v 
        LEFT JOIN certificates c ON v.certificate_id = c.id 
        ORDER BY v.timestamp DESC LIMIT 5
    ''').fetchall()
    
    # Advanced Analytics Data
    status_counts = conn.execute("SELECT ai_status, COUNT(*) FROM certificates GROUP BY ai_status").fetchall()
    chart_status = {'Genuine': 0, 'Suspicious': 0, 'Fake': 0}
    for row in status_counts:
        if row[0] in chart_status:
            chart_status[row[0]] = row[1]
            
    months_data = conn.execute('''
        SELECT strftime('%Y-%m', timestamp) as month, COUNT(*) 
        FROM verification_logs 
        GROUP BY month ORDER BY month DESC LIMIT 6
    ''').fetchall()
    chart_months = {row[0]: row[1] for row in reversed(months_data)}
    
    bins = {'0-20': 0, '21-40': 0, '41-60': 0, '61-80': 0, '81-100': 0}
    scores = conn.execute("SELECT authenticity_score FROM certificates").fetchall()
    for s in scores:
        val = s[0]
        if val is None: continue
        if val <= 20: bins['0-20'] += 1
        elif val <= 40: bins['21-40'] += 1
        elif val <= 60: bins['41-60'] += 1
        elif val <= 80: bins['61-80'] += 1
        else: bins['81-100'] += 1
        
    conn.close()
    
    blocks_count = len(blockchain.chain)
    
    return render_template('dashboard.html', 
                           users_count=users_count, 
                           certs_count=certs_count, 
                           blocks_count=blocks_count,
                           avg_score=avg_score,
                           recent_activity=recent_activity,
                           chart_status=chart_status,
                           chart_months=chart_months,
                           chart_bins=bins)

@app.route('/upload', methods=['GET', 'POST'])
def upload():
    if 'user_id' not in session or session.get('user_role') != 'admin':
        flash('Unauthorized Access. Admin role required.', 'error')
        return redirect(url_for('dashboard'))
        
    if request.method == 'POST':
        student_name = request.form['student_name']
        register_number = request.form['register_number']
        course = request.form['course']
        year = request.form['year']
        
        file = request.files['certificate']
        if file and file.filename != '':
            filename = secure_filename(file.filename)
            file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            file.save(file_path)
            
            # 1. AI Analysis via TF-IDF / OCR
            ai_result = analyze_certificate(file_path)
            score = ai_result['final_score']
            ai_status = ai_result['classification']
            
            # 2. Document Hash
            cert_hash = hash_file(file_path)
            
            # 3. Add to blockchain
            block_data = {
                "student_name": student_name,
                "register_number": register_number,
                "course": course,
                "year": year,
                "certificate_hash": cert_hash
            }
            new_block = blockchain.add_block(block_data)
            
            # 4. Save to DB
            conn = get_db_connection()
            cursor = conn.cursor()
            try:
                cursor.execute('''
                    INSERT INTO certificates 
                    (student_name, register_number, course, year, file_path, certificate_hash, blockchain_hash, authenticity_score, ai_status, uploaded_by, ai_breakdown)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (student_name, register_number, course, year, file_path, cert_hash, new_block.hash, score, ai_status, session['user_id'], json.dumps(ai_result.get('breakdown', {}))))
                cert_id = cursor.lastrowid
                conn.commit()
                
                # 5. Generate QR Code
                qr_url = request.url_root.rstrip('/') + url_for('result', cert_id=cert_id)
                qr_path = os.path.join(QR_FOLDER, f"{register_number}.png")
                generate_qr_code(qr_url, qr_path)
                
                # Embed QR onto Certificate Image
                try:
                    from PIL import Image
                    base_img = Image.open(file_path).convert("RGBA")
                    qr_img = Image.open(qr_path).convert("RGBA")
                    qr_size = int(min(base_img.width, base_img.height) * 0.15)
                    qr_img = qr_img.resize((qr_size, qr_size))
                    pos_x = base_img.width - qr_size - 20
                    pos_y = base_img.height - qr_size - 20
                    base_img.paste(qr_img, (pos_x, pos_y), qr_img)
                    base_img.convert("RGB").save(file_path)
                except Exception as e:
                    print(f"QR Embed Error: {e}")
                
                if ai_status == 'Fake':
                    flash('Fake certificate detected!', 'danger')
                elif ai_status == 'Suspicious':
                    flash('Notice: The uploaded certificate was classified as Suspicious.', 'warning')
                else:
                    flash('Certificate uploaded successfully.', 'success')
                    
                return redirect(url_for('result', cert_id=cert_id))
            except Exception as e:
                flash(f'Error saving to database: {str(e)}', 'error')
            finally:
                conn.close()
            
    return render_template('upload.html')

@app.route('/verify', methods=['GET', 'POST'])
def verify():
    if request.method == 'POST':
        register_number = request.form.get('register_number')
        # We also supported uploaded file path logic but simpler is register number
        
        conn = get_db_connection()
        cert = None
        
        if register_number:
            cert = conn.execute("SELECT * FROM certificates WHERE register_number = ?", (register_number,)).fetchone()
        
        if cert:
            # Check Blockchain
            is_valid = blockchain.is_chain_valid()
            
            # Log it
            verifier_name = session.get('user_name', 'Guest')
            conn.execute('''
                INSERT INTO verification_logs (certificate_id, verified_by, authenticity_score, result)
                VALUES (?, ?, ?, ?)
            ''', (cert['id'], verifier_name, cert['authenticity_score'], 'Verified' if is_valid else 'Blockchain Invalid'))
            conn.commit()
            conn.close()
            
            flash('Verification completed successfully.', 'success')
            return redirect(url_for('result', cert_id=cert['id']))
        else:
            conn.close()
            flash('Certificate not found in the Ledger.', 'error')
            
    return render_template('verify.html')

@app.route('/ai_analysis', methods=['GET', 'POST'])
def ai_analysis_page():
    if request.method == 'POST':
        file = request.files.get('certificate_file')
        if file and file.filename != '':
            filename = secure_filename(file.filename)
            file_path = os.path.join(app.config['UPLOAD_FOLDER'], "temp_" + filename)
            file.save(file_path)
            
            ai_result = analyze_certificate(file_path)
            
            # Cleanup temp document
            try:
                os.remove(file_path)
            except:
                pass
            
            return jsonify(ai_result)
    return render_template('ai_analysis.html')

@app.route('/result/<int:cert_id>')
def result(cert_id):
    conn = get_db_connection()
    cert = conn.execute("SELECT * FROM certificates WHERE id = ?", (cert_id,)).fetchone()
    conn.close()
    
    if not cert:
        return render_template('404.html'), 404
        
    qr_filename = f"{cert['register_number']}.png"
    
    ai_breakdown = {}
    if 'ai_breakdown' in cert.keys() and cert['ai_breakdown']:
        try:
            ai_breakdown = json.loads(cert['ai_breakdown'])
        except Exception:
            pass
    
    return render_template('result.html', cert=cert, qr_filename=qr_filename, bc_valid=blockchain.is_chain_valid(), ai_breakdown=ai_breakdown)

@app.route('/download_report/<int:cert_id>')
def download_report(cert_id):
    conn = get_db_connection()
    cert = conn.execute("SELECT * FROM certificates WHERE id = ?", (cert_id,)).fetchone()
    conn.close()
    
    if not cert:
        return "Not found", 404
        
    report_path = os.path.join(REPORTS_FOLDER, f"Report_{cert['register_number']}.pdf")
    generate_pdf_report(dict(cert), report_path)
    
    return send_file(report_path, as_attachment=True)

@app.route('/about')
def about():
    return render_template('about.html')

@app.route('/explorer')
def explorer():
    blocks = blockchain.get_all_blocks()
    return render_template('explorer.html', blocks=blocks, bc_valid=blockchain.is_chain_valid())

@app.route('/search', methods=['GET'])
def search():
    if 'user_id' not in session or session.get('user_role') != 'admin':
        flash('Unauthorized Access.', 'error')
        return redirect(url_for('dashboard'))
        
    query = request.args.get('q', '')
    conn = get_db_connection()
    if query:
        search_term = f"%{query}%"
        certs = conn.execute('''
            SELECT * FROM certificates 
            WHERE student_name LIKE ? OR register_number LIKE ? OR course LIKE ? OR year LIKE ? OR certificate_hash LIKE ?
        ''', (search_term, search_term, search_term, search_term, search_term)).fetchall()
    else:
        certs = conn.execute("SELECT * FROM certificates ORDER BY uploaded_at DESC LIMIT 50").fetchall()
    conn.close()
    return render_template('search.html', certs=certs, query=query)

@app.route('/history')
def history():
    if 'user_id' not in session:
        flash('Please login to view history.', 'warning')
        return redirect(url_for('login'))
        
    conn = get_db_connection()
    logs = conn.execute('''
        SELECT v.*, c.register_number, c.student_name 
        FROM verification_logs v 
        LEFT JOIN certificates c ON v.certificate_id = c.id 
        ORDER BY v.timestamp DESC
    ''').fetchall()
    conn.close()
    return render_template('history.html', logs=logs)

@app.route('/export/<data_type>')
def export_data(data_type):
    if 'user_id' not in session or session.get('user_role') != 'admin':
        flash('Unauthorized Access.', 'error')
        return redirect(url_for('dashboard'))
        
    export_format = request.args.get('format', 'csv').lower()
    conn = get_db_connection()
    
    if data_type == 'users':
        rows = conn.execute("SELECT id, name, email, role, is_verified, created_at FROM users").fetchall()
        headers = ['ID', 'Name', 'Email', 'Role', 'Is Verified', 'Created At']
        filename_base = "users_export"
        title = "Users Data Export"
    elif data_type == 'certificates':
        rows = conn.execute("SELECT id, student_name, register_number, course, year, authenticity_score, ai_status FROM certificates").fetchall()
        headers = ['ID', 'Student Name', 'Reg Number', 'Course', 'Year', 'AI Score', 'AI Status']
        filename_base = "certificates_export"
        title = "Certificates Data Export"
    elif data_type == 'logs':
        rows = conn.execute("SELECT id, certificate_id, verified_by, authenticity_score, result, timestamp FROM verification_logs").fetchall()
        headers = ['ID', 'Cert ID', 'Verified By', 'AI Score', 'Result', 'Timestamp']
        filename_base = "verification_logs_export"
        title = "Verification Logs Export"
    else:
        conn.close()
        return "Invalid export type", 400
        
    conn.close()
    
    if export_format == 'pdf':
        report_path = os.path.join(app.config['UPLOAD_FOLDER'], f"{filename_base}.pdf")
        generate_pdf_table(title, headers, rows, report_path)
        return send_file(report_path, as_attachment=True, download_name=f"{filename_base}.pdf")
    else:
        si = StringIO()
        cw = csv.writer(si)
        cw.writerow(headers)
        cw.writerows(rows)
        output = make_response(si.getvalue())
        output.headers["Content-Disposition"] = f"attachment; filename={filename_base}.csv"
        output.headers["Content-type"] = "text/csv"
        return output

@app.errorhandler(404)
def page_not_found(e):
    return render_template('404.html'), 404

@app.errorhandler(429)
def ratelimit_handler(e):
    flash("Too many login attempts. Please try again in 1 minute.", "error")
    return redirect(url_for('login'))

if __name__ == '__main__':
    app.run(debug=True, port=5000)
