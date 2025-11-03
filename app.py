import sys
import os
import socket
import threading
import json
import qrcode
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QLabel, QFileDialog, QTextEdit, QLineEdit, 
                             QGroupBox, QFormLayout, QMessageBox, QProgressBar)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QPixmap
import io
import tempfile
import shutil

from flask import Flask, request, send_file, jsonify
import uuid

from cryptography.fernet import Fernet

flask_app = Flask(__name__)
flask_app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024

app_instance = None
device_last_seen = {}

temp_share_folder = None

class ConfigManager:
    def __init__(self, config_file='config.json', key_file='config.json.key'):
        self.config_file = config_file
        self.key_file = key_file
        self.key = self._load_or_create_key()
        self.cipher = Fernet(self.key)
        self.config = self._load_config()
    
    def _load_or_create_key(self):
        if os.path.exists(self.key_file):
            with open(self.key_file, 'rb') as f:
                return f.read()
        else:
            key = Fernet.generate_key()
            with open(self.key_file, 'wb') as f:
                f.write(key)
            return key
    
    def _load_config(self):
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'rb') as f:
                    encrypted_data = f.read()
                decrypted_data = self.cipher.decrypt(encrypted_data)
                return json.loads(decrypted_data)
            except Exception as e:
                print(f"加载配置文件出错: {e}")
                return {}
        return {}
    
    def _save_config(self):
        try:
            json_data = json.dumps(self.config)
            encrypted_data = self.cipher.encrypt(json_data.encode())
            with open(self.config_file, 'wb') as f:
                f.write(encrypted_data)
        except Exception as e:
            print(f"保存配置文件出错: {e}")
    
    def get_save_directory(self):
        return self.config.get('save_directory', '')
    
    def set_save_directory(self, directory):
        self.config['save_directory'] = directory
        self._save_config()

@flask_app.route('/')
def index():
    try:
        client_ip = request.remote_addr
        import time
        device_last_seen[client_ip] = time.time()
        
        local_ip = None
        port = None
        if app_instance:
            local_ip = app_instance._get_local_ip()
            port = app_instance.server.port
        
        main_html_path = os.path.join(os.path.dirname(__file__), 'main.html')
        if os.path.exists(main_html_path):
            with open(main_html_path, 'r', encoding='utf-8') as f:
                html_content = f.read()
            
            shared_files_list = ""
            if temp_share_folder and os.path.exists(temp_share_folder):
                files = os.listdir(temp_share_folder)
                if files:
                    file_list_items = []
                    for filename in files:
                        file_path = os.path.join(temp_share_folder, filename)
                        if os.path.isfile(file_path):
                            if local_ip and port:
                                download_link = f"http://{local_ip}:{port}/download/{filename}"
                            else:
                                download_link = f"/download/{filename}"
                            file_list_items.append(f'<li><a href="{download_link}" download="{filename}">{filename}</a></li>')
                    
                    if file_list_items:
                        shared_files_list = "<ul>" + "".join(file_list_items) + "</ul>"
                    else:
                        shared_files_list = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
                else:
                    shared_files_list = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
            else:
                shared_files_list = "<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>"
            
            html_content = html_content.replace(
                '<!-- 可下载文件列表将在这里插入 -->', 
                f'<div id="shared-files-content">{shared_files_list}</div>' if shared_files_list else '<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>'
            )
            
            if local_ip and port:
                connection_address = f"http://{local_ip}:{port}"
                html_content = html_content.replace(
                    '<span id="connection-address">正在获取地址...</span>',
                    f'<span id="connection-address">{connection_address}</span>'
                )
            
            return html_content
        else:
            return "错误：找不到main.html文件", 500
    except Exception as e:
        print(f"加载main.html时出错: {e}")
        return f"错误：{str(e)}", 500

@flask_app.route('/upload', methods=['POST'])
def upload_file():
    try:
        save_directory = app_instance.save_directory if app_instance else os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
        if not os.path.exists(save_directory):
            os.makedirs(save_directory)
        
        files = request.files.getlist('files')
        saved_files = []
        
        for file in files:
            if file and file.filename:
                filename = str(uuid.uuid4()) + "_" + file.filename
                file_path = os.path.join(save_directory, filename)
                file.save(file_path)
                saved_files.append(file_path)
                
                if app_instance:
                    app_instance.file_received_signal.emit(file_path)
        
        success_page_path = os.path.join(os.path.dirname(__file__), 'success.html')
        if os.path.exists(success_page_path):
            with open(success_page_path, 'r', encoding='utf-8') as f:
                success_html = f.read()
            
            success_html = success_html.replace(
                '<span id="file-count">0</span>', 
                f'<span id="file-count">{len(saved_files)}</span>'
            )
            success_html = success_html.replace(
                '<span id="save-directory"></span>', 
                f'<span id="save-directory">{save_directory}</span>'
            )
            
            file_list_html = ""
            for file_path in saved_files:
                filename = os.path.basename(file_path)
                file_list_html += f"<li>{filename}</li>"
            
            success_html = success_html.replace(
                '<ul id="file-list"></ul>', 
                f'<ul id="file-list">{file_list_html}</ul>'
            )
            
            return success_html
        else:
            return """
            <!DOCTYPE html>
            <html>
            <head>
                <title>上传成功</title>
                <meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <style>
                    body {
                        font-family: Arial, sans-serif;
                        max-width: 600px;
                        margin: 0 auto;
                        padding: 20px;
                        text-align: center;
                    }
                    .success {
                        color: #4CAF50;
                        font-size: 24px;
                        margin: 20px 0;
                    }
                </style>
            </head>
            <body>
                <h2>上传成功</h2>
                <div class="success">✓ 文件已成功上传到电脑</div>
                <p>您可以关闭此页面</p>
            </body>
            </html>
            """
    except Exception as e:
        return f"文件上传失败: {str(e)}", 500

@flask_app.route('/download/<filename>')
def download_file(filename):
    try:
        if temp_share_folder and os.path.exists(temp_share_folder):
            file_path = os.path.join(temp_share_folder, filename)
            if os.path.exists(file_path) and os.path.isfile(file_path):
                return send_file(file_path, as_attachment=True, download_name=filename)
        
        return "文件不存在", 404
    except Exception as e:
        return f"文件下载失败: {str(e)}", 500

@flask_app.route('/heartbeat', methods=['POST'])
def heartbeat():
    client_ip = request.remote_addr
    import time
    device_last_seen[client_ip] = time.time()
    return jsonify({"status": "ok"})

@flask_app.route('/disconnect', methods=['POST'])
def disconnect():
    client_ip = request.remote_addr
    device_last_seen.pop(client_ip, None)
    return jsonify({"status": "disconnected"})

class FileTransferServer:
    def __init__(self):
        self.host = '0.0.0.0'
        self.port = 0
        self.server_thread = None
        self.running = False
        self.flask_server = None
        
    def start_server(self):
        try:
            global app_instance
            from werkzeug.serving import make_server
            self.flask_server = make_server(self.host, self.port, flask_app, threaded=True)
            self.port = self.flask_server.port
            self.running = True
            print(f"Flask服务器启动在 http://{self.host}:{self.port}")
            
            self.server_thread = threading.Thread(target=self.flask_server.serve_forever)
            self.server_thread.daemon = True
            self.server_thread.start()
            
            return True
        except Exception as e:
            print(f"服务器启动失败: {e}")
            return False
    
    def stop_server(self):
        self.running = False
        if self.flask_server:
            self.flask_server.shutdown()

class QRCodeGenerator:
    @staticmethod
    def generate_qr_code(data, size=(200, 200)):
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=10,
            border=4,
        )
        qr.add_data(data)
        qr.make(fit=True)
        
        img = qr.make_image(fill_color="black", back_color="white")
        return img

class FileTransferApp(QMainWindow):
    file_received_signal = pyqtSignal(str)
    connection_established_signal = pyqtSignal()
    
    def __init__(self):
        super().__init__()
        global app_instance, temp_share_folder
        app_instance = self
        
        temp_share_folder = tempfile.mkdtemp(prefix="filetransfer_")
        
        self.server = FileTransferServer()
        self.config_manager = ConfigManager()
        
        self.connection_check_timer = QTimer()
        self.connection_check_timer.timeout.connect(self.check_connection_status)
        self.connection_check_timer.start(1000)
        
        saved_directory = self.config_manager.get_save_directory()
        if saved_directory and os.path.exists(saved_directory):
            self.save_directory = saved_directory
        else:
            self.save_directory = os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
            if not os.path.exists(self.save_directory):
                try:
                    os.makedirs(self.save_directory)
                except Exception as e:
                    print(f"创建默认目录失败: {e}")
                    self.save_directory = os.path.expanduser("~/Downloads")
                    
            self.config_manager.set_save_directory(self.save_directory)
            
        self.init_ui()
        self.setup_signals()
        
    def init_ui(self):
        self.setWindowTitle("局域网文件传输工具 By:xianyuwangyou@52pojie.com")
        self.setGeometry(100, 100, 600, 600)
        self.setFixedWidth(600)  # 设置固定宽度，禁止调整窗口宽度，但允许调整高度
        
        # 设置扁平化现代风格
        self.setStyleSheet("""
            QMainWindow {
                background-color: #f0f0f0;
            }
            QGroupBox {
                font-size: 14px;
                font-weight: bold;
                color: #333;
                border: none;
                border-radius: 8px;
                margin-top: 1ex;
                background-color: white;
                padding-top: 15px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px 0 5px;
            }
            QLabel {
                color: #555;
                font-size: 12px;
            }
            QPushButton {
                background-color: #4285f4;
                border: none;
                color: white;
                padding: 8px 16px;
                border-radius: 4px;
                font-size: 12px;
                min-height: 20px;
            }
            QPushButton:hover {
                background-color: #3367d6;
            }
            QPushButton:pressed {
                background-color: #2a56c6;
            }
            QPushButton:disabled {
                background-color: #cccccc;
            }
            QLineEdit {
                padding: 8px;
                border: 1px solid #ddd;
                border-radius: 4px;
                font-size: 12px;
                background-color: white;
            }
            QTextEdit {
                border: 1px solid #ddd;
                border-radius: 4px;
                background-color: white;
                font-size: 11px;
            }
            QProgressBar {
                border: 1px solid #ddd;
                border-radius: 4px;
                text-align: center;
                background-color: #f0f0f0;
                height: 20px;
            }
            QProgressBar::chunk {
                background-color: #4285f4;
                border-radius: 3px;
            }
        """)
        
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setSpacing(5)
        main_layout.setContentsMargins(10, 10, 10, 10)
        
        qr_group = QGroupBox("连接信息")
        qr_layout = QHBoxLayout(qr_group)
        qr_layout.setSpacing(5)
        
        left_qr_layout = QVBoxLayout()
        left_qr_layout.setSpacing(5)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setMinimumSize(200, 200)
        self.qr_label.resize(200, 200)
        self.qr_label.setStyleSheet("background-color: white; border-radius: 8px;")
        left_qr_layout.addWidget(self.qr_label)
        
        self.status_label = QLabel("正在生成QR码...")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("font-size: 12px; color: #666; background-color: white; padding: 8px; border-radius: 6px;")
        left_qr_layout.addWidget(self.status_label)
        left_qr_layout.addStretch()
        
        right_qr_layout = QVBoxLayout()
        right_qr_layout.setSpacing(8)
        service_label = QLabel("服务情况:")
        service_label.setStyleSheet("font-weight: bold; color: #333;")
        right_qr_layout.addWidget(service_label)
        self.service_status_label = QLabel("服务未启动")
        self.service_status_label.setStyleSheet("color: red; font-size: 12px; padding: 5px; background-color: #f9f9f9; border-radius: 4px;")
        right_qr_layout.addWidget(self.service_status_label)
        
        connection_label = QLabel("连接情况:")
        connection_label.setStyleSheet("font-weight: bold; color: #333;")
        right_qr_layout.addWidget(connection_label)
        self.connection_status_label = QLabel("未连接")
        self.connection_status_label.setStyleSheet("color: red; font-size: 12px; padding: 5px; background-color: #f9f9f9; border-radius: 4px;")
        right_qr_layout.addWidget(self.connection_status_label)
        
        devices_label = QLabel("连接设备列表:")
        devices_label.setStyleSheet("font-weight: bold; color: #333;")
        right_qr_layout.addWidget(devices_label)
        self.connected_devices_text = QTextEdit()
        self.connected_devices_text.setReadOnly(True)
        self.connected_devices_text.setMaximumHeight(100)
        self.connected_devices_text.setStyleSheet("font-size: 11px;")
        right_qr_layout.addWidget(self.connected_devices_text)
        right_qr_layout.addStretch()
        
        qr_layout.addLayout(left_qr_layout)
        qr_layout.addLayout(right_qr_layout)
        
        # 创建文件传输区域，保持左右分栏布局
        transfer_group = QGroupBox("文件传输")
        transfer_layout = QHBoxLayout(transfer_group)
        transfer_layout.setSpacing(5)
        
        # 左侧区域 - 从手机接收文件
        receive_group = QGroupBox("从手机接收文件")
        receive_layout = QVBoxLayout(receive_group)
        receive_layout.setSpacing(5)
        
        receive_label = QLabel("从手机接收:")
        receive_label.setStyleSheet("font-weight: bold; color: #333;")
        receive_layout.addWidget(receive_label)
        self.received_files_text = QTextEdit()
        self.received_files_text.setReadOnly(True)
        self.received_files_text.setStyleSheet("font-size: 11px;")
        receive_layout.addWidget(self.received_files_text)
        
        dir_group = QGroupBox("保存设置")
        dir_layout = QFormLayout(dir_group)
        dir_layout.setSpacing(5)
        dir_layout.setLabelAlignment(Qt.AlignLeft)
        
        self.dir_line_edit = QLineEdit()
        self.dir_line_edit.setText(self.save_directory)
        dir_layout.addRow("保存目录:", self.dir_line_edit)
        
        button_layout = QHBoxLayout()
        button_layout.setSpacing(5)
        self.browse_button = QPushButton("选择目录")
        self.browse_button.clicked.connect(self.browse_directory)
        self.open_dir_button = QPushButton("打开目录")
        self.open_dir_button.clicked.connect(self.open_save_directory)
        button_layout.addWidget(self.browse_button)
        button_layout.addWidget(self.open_dir_button)
        button_layout.addStretch()
        
        dir_layout.addRow("", button_layout)
        receive_layout.addWidget(dir_group)
        
        # 右侧区域 - 发送文件到手机
        send_group = QGroupBox("发送文件到手机")
        send_layout = QVBoxLayout(send_group)
        send_layout.setSpacing(5)
        
        send_label = QLabel("发送到手机的文件:")
        send_label.setStyleSheet("font-weight: bold; color: #333;")
        send_layout.addWidget(send_label)
        self.sent_files_text = QTextEdit()
        self.sent_files_text.setReadOnly(True)
        self.sent_files_text.setStyleSheet("font-size: 11px;")
        send_layout.addWidget(self.sent_files_text)
        
        self.send_progress_bar = QProgressBar()
        self.send_progress_bar.setVisible(False)
        send_layout.addWidget(self.send_progress_bar)
        
        send_buttons_layout = QHBoxLayout()
        send_buttons_layout.setSpacing(5)
        self.select_file_button = QPushButton("选择文件")
        self.select_file_button.clicked.connect(self.select_files)
        self.send_button = QPushButton("发送到手机")
        self.send_button.clicked.connect(self.send_file)
        self.send_button.setEnabled(False)
        send_buttons_layout.addWidget(self.select_file_button)
        send_buttons_layout.addWidget(self.send_button)
        send_buttons_layout.addStretch()
        
        send_layout.addLayout(send_buttons_layout)
        
        # 将左右两个功能区域添加到文件传输布局中
        transfer_layout.addWidget(receive_group)
        transfer_layout.addWidget(send_group)
        
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        
        main_layout.addWidget(qr_group)
        main_layout.addWidget(transfer_group)
        main_layout.addWidget(self.progress_bar)
        
        self.start_server_thread()
        
    def setup_signals(self):
        self.file_received_signal.connect(self.on_file_received)
        self.connection_established_signal.connect(self.on_connection_established)
        
    def update_qr_code(self):
        local_ip = self._get_local_ip()
        
        port = self.server.port
        
        connection_url = f"http://{local_ip}:{port}"
        
        qr_img = QRCodeGenerator.generate_qr_code(connection_url)
        
        qr_img = qr_img.convert("RGB")
        byte_array = io.BytesIO()
        qr_img.save(byte_array, format='PNG')
        byte_array.seek(0)
        
        pixmap = QPixmap()
        pixmap.loadFromData(byte_array.getvalue())
        
        self.qr_label.setPixmap(pixmap.scaled(200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.status_label.setText(f"扫描QR码或在手机浏览器中访问: \n{connection_url}")
        
        self.service_status_label.setText("服务已启动")
        self.service_status_label.setStyleSheet("color: green")
        self.connection_status_label.setText("等待连接...")
        self.connection_status_label.setStyleSheet("color: blue")
        
    def _get_local_ip(self):
        local_ip = None
        
        try:
            import netifaces
            interfaces = netifaces.interfaces()
            
            wireless_interfaces = [iface for iface in interfaces if iface.startswith(('wlan', 'wlp', 'wifi', 'wl'))]
            
            for iface in wireless_interfaces:
                if netifaces.AF_INET in netifaces.ifaddresses(iface):
                    addrs = netifaces.ifaddresses(iface)[netifaces.AF_INET]
                    for addr in addrs:
                        ip = addr['addr']
                        if (ip.startswith("192.168.") or ip.startswith("10.") or 
                            (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31)):
                            local_ip = ip
                            break
                if local_ip:
                    break
            
            if not local_ip:
                for iface in interfaces:
                    if iface.startswith('lo'):
                        continue
                    
                    if netifaces.AF_INET in netifaces.ifaddresses(iface):
                        addrs = netifaces.ifaddresses(iface)[netifaces.AF_INET]
                        for addr in addrs:
                            ip = addr['addr']
                            if (not ip.startswith("127.") and not ip.startswith("169.254.") and
                                (ip.startswith("192.168.") or ip.startswith("10.") or 
                                (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31))):
                                local_ip = ip
                                break
                    if local_ip:
                        break
        except ImportError:
            pass
        except Exception:
            pass
        
        if not local_ip:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                local_ip = s.getsockname()[0]
                s.close()
            except Exception:
                pass
        
        if not local_ip:
            try:
                hostname = socket.gethostname()
                ip_list = socket.gethostbyname_ex(hostname)[2]
                for ip in ip_list:
                    if (not ip.startswith("127.") and not ip.startswith("169.254.") and not ip.startswith("::1") and
                        (ip.startswith("192.168.") or ip.startswith("10.") or 
                        (ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31))):
                        local_ip = ip
                        break
            except Exception:
                pass
        
        if not local_ip:
            local_ip = "127.0.0.1"
            
        return local_ip
            
    def browse_directory(self):
        directory = QFileDialog.getExistingDirectory(self, "选择保存目录", self.save_directory)
        if directory:
            self.save_directory = directory
            self.dir_line_edit.setText(directory)
            self.config_manager.set_save_directory(directory)
            
    def open_save_directory(self):
        directory = self.save_directory
        if os.path.exists(directory):
            try:
                if sys.platform == "win32":
                    os.startfile(directory)
                elif sys.platform == "darwin":
                    os.system(f"open '{directory}'")
                else:
                    os.system(f"xdg-open '{directory}'")
            except Exception as e:
                QMessageBox.warning(self, "错误", f"无法打开目录: {str(e)}")
        else:
            QMessageBox.warning(self, "错误", "目录不存在")
            
    def start_server_thread(self):
        self.server_thread = threading.Thread(target=self.run_server)
        self.server_thread.daemon = True
        self.server_thread.start()
        
    def run_server(self):
        global app_instance
        app_instance = self
        if self.server.start_server():
            QTimer.singleShot(0, self.update_qr_code)
            
            self.service_status_label.setText("服务运行中")
            self.service_status_label.setStyleSheet("color: green")
            self.connection_established_signal.emit()
            
    def on_connection_established(self):
        self.send_button.setEnabled(True)
        
    def select_files(self):
        file_paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送的文件")
        if file_paths:
            self.sent_files_text.clear()
            for file_path in file_paths:
                self.sent_files_text.append(file_path)
                
    def send_file(self):
        file_paths = []
        text_content = self.sent_files_text.toPlainText()
        if text_content:
            file_paths = text_content.split('\n')
            file_paths = [path.strip() for path in file_paths if path.strip()]
        
        if not file_paths:
            file_paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送的文件")
            if not file_paths:
                return
            self.sent_files_text.clear()
            for file_path in file_paths:
                self.sent_files_text.append(file_path)
        
        if file_paths:
            self.send_progress_bar.setVisible(True)
            self.send_progress_bar.setRange(0, len(file_paths))
            self.send_progress_bar.setValue(0)
            
            self.select_file_button.setEnabled(False)
            self.send_button.setEnabled(False)
            self.send_button.setText("发送中...")
            
            send_thread = threading.Thread(target=self.send_files_thread, args=(file_paths,))
            send_thread.daemon = True
            send_thread.start()
    
    def send_files_thread(self, file_paths):
        try:
            global temp_share_folder
            if temp_share_folder and os.path.exists(temp_share_folder):
                shutil.rmtree(temp_share_folder)
            os.makedirs(temp_share_folder)
            
            success_count = 0
            for file_path in file_paths:
                if not os.path.exists(file_path):
                    print(f"文件不存在: {file_path}")
                    continue
                
                filename = os.path.basename(file_path)
                dest_path = os.path.join(temp_share_folder, filename)
                shutil.copy2(file_path, dest_path)
                success_count += 1
            
            if success_count > 0:
                message = f"已成功发送 {success_count} 个文件到手机"
                if success_count < len(file_paths):
                    message += f"（共{len(file_paths)}个文件）"
                    
                QTimer.singleShot(0, lambda: self.show_simple_message(message))
            else:
                QTimer.singleShot(0, lambda: self.show_simple_message("发送文件失败"))
                
        except Exception as e:
            print(f"发送文件时出错: {e}")
            QTimer.singleShot(0, lambda: self.show_simple_message(f"发送失败: {str(e)}"))
        finally:
            QTimer.singleShot(0, self.finish_send)
                                
    def finish_send(self):
        QTimer.singleShot(0, lambda: self.select_file_button.setEnabled(True))
        QTimer.singleShot(0, lambda: self.send_button.setEnabled(True))
        QTimer.singleShot(0, lambda: self.send_button.setText("发送到手机"))
        QTimer.singleShot(0, lambda: self.send_progress_bar.setVisible(False))
        
    def show_simple_message(self, message="文件已准备就绪，请在手机网页上刷新页面查看可下载文件"):
        self.statusBar().showMessage(message, 5000)
    
    def on_file_received(self, file_path):
        filename = os.path.basename(file_path)
        self.received_files_text.append(f"✓ 已接收: {filename}")
        
    def check_connection_status(self):
        import time
        current_time = time.time()
        
        devices_to_remove = []
        for ip, last_seen in device_last_seen.items():
            if current_time - last_seen > 6:
                devices_to_remove.append(ip)
        
        for ip in devices_to_remove:
            device_last_seen.pop(ip, None)
        
        connected_device_count = len(device_last_seen)
        
        if connected_device_count > 0:
            self.connection_status_label.setText("已连接")
            self.connection_status_label.setStyleSheet("color: green")
        else:
            self.connection_status_label.setText("未连接")
            self.connection_status_label.setStyleSheet("color: red")
        
        current_devices_text = self.connected_devices_text.toPlainText()
        current_devices = set()
        if current_devices_text:
            current_devices = set(line.strip() for line in current_devices_text.split('\n') if line.strip())
        
        actual_devices = set(device_last_seen.keys())
        
        if current_devices != actual_devices:
            self.connected_devices_text.clear()
            for ip in actual_devices:
                self.connected_devices_text.append(f"设备 {ip} 已连接")
        
    def closeEvent(self, event):
        self.connection_check_timer.stop()
        
        self.server.stop_server()
        
        global temp_share_folder
        if temp_share_folder and os.path.exists(temp_share_folder):
            try:
                shutil.rmtree(temp_share_folder)
                print(f"已删除临时文件夹: {temp_share_folder}")
            except Exception as e:
                print(f"删除临时文件夹失败: {e}")
                
        event.accept()

def main():
    app = QApplication(sys.argv)
    window = FileTransferApp()
    window.show()
    sys.exit(app.exec_())

if __name__ == "__main__":
    main()