from flask import Flask, render_template, jsonify, request
from flask_cors import CORS
import json
import os
from datetime import datetime

app = Flask(__name__)
CORS(app)

# In-memory storage simulation
storage_data = {
    "total_capacity": "2.1 TB",
    "used_capacity": "1.4 TB",
    "available_capacity": "700 GB",
    "usage_percent": 66.7,
    "uptime": "12d 04h",
    "transfer_rate": "125 MB/s",
    "status": "online",
    "volumes": [
        {"name": "Volume 1", "size": "2.0 TB", "used": "1.3 TB", "free": "700 GB", "usage": 65, "status": "online"},
        {"name": "Volume 2", "size": "500 GB", "used": "350 GB", "free": "150 GB", "usage": 70, "status": "warning"},
        {"name": "Volume 3", "size": "1.0 TB", "used": "200 GB", "free": "800 GB", "usage": 20, "status": "online"}
    ],
    "users": [
        {"name": "admin", "ip": "192.168.1.50", "connected_since": "2024-01-15 14:30", "transfer": "2.3 GB", "status": "online"},
        {"name": "user01", "ip": "192.168.1.52", "connected_since": "2024-01-15 15:15", "transfer": "842 MB", "status": "online"},
        {"name": "user02", "ip": "192.168.1.55", "connected_since": "2024-01-15 13:45", "transfer": "1.2 GB", "status": "online"},
        {"name": "guest", "ip": "192.168.1.88", "connected_since": "2024-01-15 16:02", "transfer": "128 MB", "status": "offline"}
    ],
    "notifications": {
        "storage_alert": True,
        "daily_summary": True,
        "sms_alerts": False
    },
    "settings": {
        "network_speed": "auto",
        "protocol": "smb3"
    }
}

@app.route('/')
def index():
    """Serve the main dashboard HTML"""
    return render_template('nas-dashboard.html')

@app.route('/api/storage')
def api_storage():
    """API endpoint for storage data"""
    return jsonify({
        "total_capacity": storage_data["total_capacity"],
        "used_capacity": storage_data["used_capacity"],
        "available_capacity": storage_data["available_capacity"],
        "usage_percent": storage_data["usage_percent"],
        "uptime": storage_data["uptime"],
        "transfer_rate": storage_data["transfer_rate"],
        "status": storage_data["status"]
    })

@app.route('/api/volumes')
def api_volumes():
    """API endpoint for volume data"""
    return jsonify({"volumes": storage_data["volumes"]})

@app.route('/api/users')
def api_users():
    """API endpoint for connected users"""
    return jsonify({"users": storage_data["users"]})

@app.route('/api/settings')
def api_settings():
    """API endpoint for settings"""
    return jsonify(storage_data["settings"])

@app.route('/api/notifications')
def api_notifications():
    """API endpoint for notifications"""
    return jsonify(storage_data["notifications"])

@app.route('/api/update', methods=['POST'])
def api_update():
    """API endpoint to update storage data"""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400
    
    # Update storage metrics
    if 'usage_percent' in data:
        storage_data['usage_percent'] = data['usage_percent']
        # Update progress bar width proportionally
        if storage_data['usage_percent'] > 80:
            storage_data['status'] = 'warning'
        elif storage_data['usage_percent'] > 50:
            storage_data['status'] = 'online'
        else:
            storage_data['status'] = 'online'
    
    if 'transfer_rate' in data:
        storage_data['transfer_rate'] = data['transfer_rate']
    
    if 'uptime' in data:
        storage_data['uptime'] = data['uptime']
    
    return jsonify({"status": "updated", "data": storage_data})

@app.route('/api/add-user', methods=['POST'])
def api_add_user():
    """API endpoint to add a new user"""
    data = request.get_json()
    if not data or not 'name' in data or not 'ip' in data:
        return jsonify({"error": "Name and IP required"}), 400
    
    new_user = {
        "name": data['name'],
        "ip": data['ip'],
        "connected_since": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "transfer": "0 MB",
        "status": "online"
    }
    
    storage_data["users"].append(new_user)
    return jsonify({"status": "added", "user": new_user})

@app.route('/api/health')
def health():
    """Health check endpoint"""
    return jsonify({"status": "healthy", "timestamp": datetime.now().isoformat()})

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print(f"\n" + "="*60)
    print("  NAS STORAGE DASHBOARD")
    print("="*60)
    print(f"  Local URL: http://127.0.0.1:{port}")
    print(f"  Network URL: http://0.0.0.0:{port}")
    print("="*60)
    print("  Press Ctrl+C to stop the server")
    print("="*60 + "\n")
    app.run(host='0.0.0.0', port=port, debug=False)