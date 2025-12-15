from flask import Flask, request, jsonify, render_template, Response
import sqlite3
import math
import csv
import io
from datetime import datetime

app = Flask(__name__)

# --- DATABASE SETUP ---
def init_db():
    conn = sqlite3.connect('pangolin_data.db')
    c = conn.cursor()
    
    # 1. Bearings (Raw Data)
    c.execute('''CREATE TABLE IF NOT EXISTS raw_bearings 
                 (id INTEGER PRIMARY KEY, group_id TEXT, pango_id TEXT, 
                  observer TEXT, obs_lat REAL, obs_lon REAL, bearing REAL, timestamp DATETIME)''')
    
    # 2. Fixes (Calculated Results)
    c.execute('''CREATE TABLE IF NOT EXISTS calculated_fixes 
                 (id INTEGER PRIMARY KEY, group_id TEXT, pango_id TEXT, 
                  calc_lat REAL, calc_lon REAL, timestamp DATETIME, note TEXT)''')

    # 3. Animals (List)
    c.execute('''CREATE TABLE IF NOT EXISTS animals 
                 (id TEXT PRIMARY KEY, created_at DATETIME)''')

    c.execute("SELECT count(*) FROM animals")
    if c.fetchone()[0] == 0:
        defaults = [(f"P{i:02d}", datetime.now()) for i in range(1, 17)]
        c.executemany("INSERT INTO animals VALUES (?,?)", defaults)
        conn.commit()
        
    conn.commit()
    conn.close()

init_db()

# --- MATH HELPER ---
def calculate_intersection(lat1, lon1, brng1, lat2, lon2, brng2):
    try:
        # Check if too close
        if abs(lat1 - lat2) < 0.0001 and abs(lon1 - lon2) < 0.0001:
            return "Error: Locations too close"

        lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
        brng1, brng2 = map(math.radians, [brng1, brng2])
        dLat, dLon = lat2 - lat1, lon2 - lon1
        
        dist_12 = 2 * math.asin(math.sqrt(math.sin(dLat/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dLon/2)**2))
        if dist_12 == 0: return "Error: Distance zero"

        brng_a = math.acos((math.sin(lat2) - math.sin(lat1)*math.cos(dist_12)) / (math.sin(dist_12)*math.cos(lat1)))
        if math.sin(lon2 - lon1) < 0: brng_a = 2 * math.pi - brng_a
        
        ang_1 = (brng1 - brng_a + 2*math.pi) % (2*math.pi)
        ang_2 = (2*math.pi + brng_a - math.pi - brng2) % (2*math.pi)

        if math.sin(ang_1) == 0 and math.sin(ang_2) == 0: return "Error: Parallel lines"

        ang_3 = math.acos(-math.cos(ang_1)*math.cos(ang_2) + math.sin(ang_1)*math.sin(ang_2)*math.cos(dist_12))
        dist_13 = math.atan2(math.sin(dist_12)*math.sin(ang_1)*math.sin(ang_2), math.cos(ang_2)+math.cos(ang_1)*math.cos(ang_3))
        lat3 = math.asin(math.sin(lat1)*math.cos(dist_13) + math.cos(lat1)*math.sin(dist_13)*math.cos(brng1))
        dLon_13 = math.atan2(math.sin(brng1)*math.sin(dist_13)*math.cos(lat1), math.cos(dist_13)-math.sin(lat1)*math.sin(lat3))
        
        return (math.degrees(lat3), math.degrees(lon1 + dLon_13))
    except Exception as e:
        return f"Error: {str(e)}"

# --- MAIN APP ROUTES ---
@app.route('/')
def home():
    return render_template('index.html')

@app.route('/get_animals')
def get_animals():
    conn = sqlite3.connect('pangolin_data.db')
    c = conn.cursor()
    c.execute("SELECT id FROM animals ORDER BY id")
    animals = [row[0] for row in c.fetchall()]
    conn.close()
    return jsonify(animals)

@app.route('/add_animal', methods=['POST'])
def add_animal():
    new_id = request.json.get('id')
    conn = sqlite3.connect('pangolin_data.db')
    try:
        conn.execute("INSERT INTO animals VALUES (?,?)", (new_id, datetime.now()))
        conn.commit()
        return jsonify({"status": "added"})
    except:
        return jsonify({"status": "exists"})
    finally:
        conn.close()

@app.route('/sync', methods=['POST'])
def sync_data():
    try:
        incoming_data = request.json 
        results = []
        conn = sqlite3.connect('pangolin_data.db')
        c = conn.cursor()
        
        # 1. Save Raw
        for item in incoming_data:
            c.execute("INSERT INTO raw_bearings (group_id, pango_id, observer, obs_lat, obs_lon, bearing, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (item['group_id'], item['pango_id'], item.get('observer','--'), item['lat'], item['lon'], item['bearing'], item['time']))
        conn.commit()

        # 2. Calculate Fixes
        unique_groups = set(item['group_id'] for item in incoming_data)
        for gid in unique_groups:
            c.execute("SELECT id FROM calculated_fixes WHERE group_id = ?", (gid,))
            if c.fetchone(): continue 
            
            c.execute("SELECT obs_lat, obs_lon, bearing, pango_id FROM raw_bearings WHERE group_id = ?", (gid,))
            readings = c.fetchall()
            
            if len(readings) >= 2:
                r1, r2 = readings[0], readings[1]
                res = calculate_intersection(r1[0], r1[1], r1[2], r2[0], r2[1], r2[2])
                
                if isinstance(res, tuple):
                    c.execute("INSERT INTO calculated_fixes (group_id, pango_id, calc_lat, calc_lon, timestamp, note) VALUES (?, ?, ?, ?, ?, ?)",
                              (gid, r1[3], res[0], res[1], datetime.now(), "Success"))
                    results.append(f"✅ {gid}: Found {r1[3]}")
                else:
                    results.append(f"⚠️ {gid}: {res}")

        conn.commit()
        conn.close()
        return jsonify({"status": "success", "messages": results})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/download_csv')
def download_csv():
    conn = sqlite3.connect('pangolin_data.db')
    c = conn.cursor()
    c.execute("SELECT * FROM raw_bearings")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Group_ID', 'Pangolin_ID', 'Observer', 'Lat', 'Lon', 'Bearing', 'Time'])
    writer.writerows(c.fetchall())
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-disposition": "attachment; filename=pangolin_raw_data.csv"})

# --- DASHBOARD & NEW DOWNLOAD ROUTES ---
@app.route('/dashboard')
def dashboard():
    return render_template('dashboard.html')

@app.route('/api/data')
def api_data():
    conn = sqlite3.connect('pangolin_data.db')
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM raw_bearings")
    raw = [dict(row) for row in c.fetchall()]
    c.execute("SELECT * FROM calculated_fixes")
    fixes = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify({"raw": raw, "fixes": fixes})

@app.route('/download_fixes')
def download_fixes():
    conn = sqlite3.connect('pangolin_data.db')
    c = conn.cursor()
    
    # FIX: Use lowercase 'group_id' and 'pango_id' to match the database table
    c.execute("SELECT group_id, pango_id, calc_lat, calc_lon, timestamp, note FROM calculated_fixes")
    
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Group_ID', 'Pangolin_ID', 'Lat', 'Lon', 'Time', 'Note'])
    writer.writerows(c.fetchall())
    
    return Response(output.getvalue(), mimetype="text/csv", headers={"Content-disposition": "attachment; filename=pangolin_final_locations.csv"})
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)