import sys
import os
import socket
import threading
import json
import qrcode
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QLabel, QFileDialog, QTextEdit, QLineEdit, 
                             QGroupBox, QFormLayout, QMessageBox, QProgressBar, QCheckBox)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QPixmap, QDragEnterEvent, QDropEvent
import io
import tempfile
import shutil

from flask import Flask, request, send_file, jsonify
import uuid

from cryptography.fernet import Fernet

# HTML模板定义
MAIN_HTML_TEMPLATE = '''<!DOCTYPE html>
<html>
<head>
    <title>文件传输</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            font-family: Arial, sans-serif;
            max-width: 600px;
            margin: 0 auto;
            padding: 20px;
        }
        .file-input-container {
            margin: 20px 0;
        }
        input[type="file"] {
            margin: 10px 0;
            padding: 10px;
            border: 1px solid #ddd;
            border-radius: 4px;
            width: 100%;
            box-sizing: border-box;
        }
        input[type="submit"] {
            background-color: #4CAF50;
            color: white;
            padding: 12px 20px;
            border: none;
            border-radius: 4px;
            cursor: pointer;
            width: 100%;
            font-size: 16px;
            margin: 5px 0;
        }
        input[type="submit"]:hover {
            background-color: #45a049;
        }
        input[type="submit"]:disabled {
            background-color: #cccccc;
            cursor: not-allowed;
        }
        .info {
            background-color: #e7f3ff;
            border-left: 6px solid #2196F3;
            padding: 10px;
            margin: 20px 0;
        }
        .warning {
            background-color: #fff3cd;
            border-left: 6px solid #ffc107;
            padding: 10px;
            margin: 20px 0;
        }
        .error {
            background-color: #f8d7da;
            border-left: 6px solid #dc3545;
            padding: 10px;
            margin: 20px 0;
        }
        .progress {
            display: none;
            margin: 20px 0;
        }
        .progress-bar {
            width: 100%;
            height: 30px;
            background-color: #f0f0f0;
            border-radius: 5px;
            overflow: hidden;
            position: relative;
        }
        .progress-fill {
            height: 100%;
            background-color: #4CAF50;
            width: 0%;
            transition: width 0.3s;
        }
        .progress-text {
            position: absolute;
            top: 50%;
            left: 50%;
            transform: translate(-50%, -50%);
            font-size: 14px;
            color: #000;
            font-weight: bold;
            text-shadow: 0 0 2px #fff;
        }
        .speed-text {
            float: left;
            font-size: 14px;
            color: #666;
        }
        .size-text {
            float: right;
            font-size: 14px;
            color: #666;
        }
        .progress-info {
            overflow: hidden;
            margin-top: 5px;
        }
        .download-section {
            background-color: #f9f9f9;
            border: 1px solid #ddd;
            border-radius: 4px;
            padding: 15px;
            margin: 20px 0;
        }
        .troubleshooting {
            background-color: #d1ecf1;
            border-left: 6px solid #0c5460;
            padding: 15px;
            margin: 20px 0;
        }
        .troubleshooting h3 {
            margin-top: 0;
        }
        .troubleshooting ul {
            margin: 10px 0;
            padding-left: 20px;
        }
        .troubleshooting li {
            margin-bottom: 8px;
        }
        .upload-section {
            background-color: #f9f9f9;
            border: 1px solid #ddd;
            border-radius: 4px;
            padding: 15px;
            margin: 20px 0;
        }
    </style>
</head>
<body>
    <h2>局域网文件传输</h2>
    
    <div class="download-section">
        <h3>从电脑下载文件</h3>
        <!-- 可下载文件列表将在这里插入 -->
        <div id="shared-files-list"></div>
        <input type="submit" id="downloadAllButton" value="全部下载">
    </div>
    
    <div class="upload-section">
        <h3>发送文件到电脑</h3>        
        <form id="uploadForm" action="/upload" method="post" enctype="multipart/form-data">
            <div class="file-input-container">
                <label for="fileInput">选择文件:</label>
                <input type="file" name="files" id="fileInput" accept="*/*" multiple required>
                <p><small>提示: 按住Ctrl键(或在移动设备上依次点击)可选择多个文件</small></p>
            </div>
            <input type="submit" id="uploadButton" value="上传到电脑">
        </form>
        
        <div id="progressContainer" class="progress">
            <div class="progress-bar">
                <div id="progressFill" class="progress-fill"></div>
                <div id="progressText" class="progress-text">0%</div>
            </div>
            <div class="progress-info">
                <div id="speedText" class="speed-text"></div>
                <div id="sizeText" class="size-text"></div>
            </div>
        </div>
        
        <div id="errorContainer" class="error" style="display: none;">
            <p id="errorMessage">发生错误</p>
        </div>
        
        <hr>
        <p><small>上传的文件将保存在已选择的指定目录中。</small></p>
    </div>
    
    <script>
        // 页面加载完成后显示连接地址
        window.addEventListener('load', function() {
            // 从URL中提取连接地址
            var url = window.location.href;
            document.getElementById('connection-address').textContent = url;
        });
        
        // 心跳检测机制
        let heartbeatInterval;
        
        function sendHeartbeat() {
            fetch('/heartbeat', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({ status: 'alive' })
            }).catch(err => {
                console.log('Heartbeat failed:', err);
            });
        }
        
        // 页面加载完成后开始心跳检测
        window.addEventListener('load', function() {
            console.log('页面加载完成');
            // 每2秒发送一次心跳
            heartbeatInterval = setInterval(sendHeartbeat, 2000);
            // 发送初次心跳
            sendHeartbeat();
        });
        
        // 页面关闭前发送断开连接信号
        window.addEventListener('beforeunload', function() {
            if (heartbeatInterval) {
                clearInterval(heartbeatInterval);
            }
            // 尝试发送断开连接信号（可能不会成功）
            navigator.sendBeacon('/disconnect', JSON.stringify({ status: 'disconnected' }));
        });
        
        // 检查浏览器是否支持必要的功能
        if (!window.FormData) {
            alert('您的浏览器不支持必要的功能，请升级或更换浏览器');
        }
        
        // 全部下载功能
        document.getElementById('downloadAllButton').addEventListener('click', function() {
            // 检查是否有可下载的文件
            const downloadLinks = document.querySelectorAll('#shared-files-content ul li');
            if (downloadLinks.length === 0) {
                alert('没有可下载的文件');
                return;
            }
            
            // 直接跳转到打包下载端点
            window.location.href = '/download_all';
        });
        
        document.getElementById('uploadForm').addEventListener('submit', function(e) {
            e.preventDefault();
            
            const fileInput = document.getElementById('fileInput');
            const files = fileInput.files;
            
            if (files.length === 0) {
                alert('请选择至少一个文件');
                return;
            }
            
            // 隐藏错误信息
            document.getElementById('errorContainer').style.display = 'none';
            
            // 禁用上传按钮
            const uploadButton = document.getElementById('uploadButton');
            uploadButton.disabled = true;
            uploadButton.value = '上传中...';
            
            // 显示进度条
            const progressContainer = document.getElementById('progressContainer');
            progressContainer.style.display = 'block';
            
            const progressFill = document.getElementById('progressFill');
            const progressText = document.getElementById('progressText');
            const speedText = document.getElementById('speedText'); // 传输速度显示元素
            const sizeText = document.getElementById('sizeText'); // 已完成数据量显示元素
            
            // 对所有文件使用断点续传
            uploadFilesWithResume(files, 
                function(percentComplete, speedInfo, sizeInfo) {
                    progressFill.style.width = percentComplete + '%';
                    progressText.textContent = Math.round(percentComplete) + '%';
                    // 显示传输速度信息
                    if (speedInfo) {
                        speedText.textContent = speedInfo;
                    }
                    // 显示已完成数据量信息
                    if (sizeInfo) {
                        sizeText.textContent = sizeInfo;
                    }
                },
                function(responseText) {
                    // 上传成功，显示服务器返回的内容
                    if (responseText) {
                        document.open();
                        document.write(responseText);
                        document.close();
                    } else {
                        // 如果没有返回内容，显示默认成功消息
                        progressText.textContent = '100%';
                        speedText.textContent = ''; // 清除速度显示
                        sizeText.textContent = ''; // 清除数据量显示
                        uploadButton.disabled = false;
                        uploadButton.value = '上传到电脑';
                        setTimeout(() => {
                            progressContainer.style.display = 'none';
                        }, 3000);
                    }
                },
                function(error) {
                    progressText.textContent = '上传失败';
                    speedText.textContent = ''; // 清除速度显示
                    sizeText.textContent = ''; // 清除数据量显示
                    uploadButton.disabled = false;
                    uploadButton.value = '上传到电脑';
                    setTimeout(() => {
                        progressContainer.style.display = 'none';
                    }, 3000);
                    
                    // 显示错误信息
                    document.getElementById('errorMessage').textContent = '上传失败: ' + error;
                    document.getElementById('errorContainer').style.display = 'block';
                }
            );
        });
        
        // 上传多个文件（支持断点续传）
        function uploadFilesWithResume(files, onProgress, onSuccess, onError) {
            let totalFiles = files.length;
            let completedFiles = 0;
            let totalBytes = 0;
            let uploadedBytes = 0; // 已上传的总字节数
            let fileUploadInfo = []; // 存储每个文件的上传信息
            let uploadedFileNames = []; // 存储已上传的文件名
            let startTime = Date.now(); // 记录开始上传时间
            let endTime = 0; // 记录上传结束时间
            
            // 初始化文件上传信息
            for (let i = 0; i < files.length; i++) {
                fileUploadInfo[i] = {
                    file: files[i],
                    uploadedBytes: 0,
                    totalBytes: files[i].size
                };
                totalBytes += files[i].size;
            }
            
            // 格式化总数据量显示
            function formatSize(bytes) {
                if (bytes > 1024 * 1024) {
                    return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
                } else if (bytes > 1024) {
                    return (bytes / 1024).toFixed(2) + ' KB';
                } else {
                    return bytes + ' B';
                }
            }
            
            // 逐个上传文件
            function uploadNextFile(index) {
                if (index >= files.length) {
                    // 所有文件上传完成，确保此时才触发成功通知
                    endTime = Date.now(); // 记录结束时间
                    const totalTime = (endTime - startTime) / 1000; // 总用时（秒）
                    const averageSpeed = totalBytes / totalTime; // 平均速度（字节/秒）
                    
                    // 格式化平均速度
                    let speedInfo = '';
                    if (averageSpeed > 1024 * 1024) {
                        speedInfo = (averageSpeed / (1024 * 1024)).toFixed(2) + ' MB/s';
                    } else if (averageSpeed > 1024) {
                        speedInfo = (averageSpeed / 1024).toFixed(2) + ' KB/s';
                    } else {
                        speedInfo = averageSpeed.toFixed(2) + ' B/s';
                    }
                    
                    // 格式化总数据量
                    const totalSizeInfo = formatSize(totalBytes);
                    
                    const successHtml = `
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
                                }
                                .success {
                                    background-color: #dff0d8;
                                    border-left: 6px solid #4CAF50;
                                    padding: 10px;
                                    margin: 20px 0;
                                }
                                ul {
                                    margin: 10px 0;
                                    padding-left: 20px;
                                }
                                a {
                                    color: #4CAF50;
                                    text-decoration: none;
                                }
                                a:hover {
                                    text-decoration: underline;
                                }
                                .transfer-stats {
                                    background-color: #d1ecf1;
                                    border-left: 6px solid #0c5460;
                                    padding: 10px;
                                    margin: 15px 0;
                                    font-size: 14px;
                                }
                                .save-location {
                                    background-color: #fff3cd;
                                    border-left: 6px solid #ffc107;
                                    padding: 10px;
                                    margin: 15px 0;
                                    font-size: 14px;
                                }
                                .file-list {
                                    background-color: #d4edda;
                                    border-left: 6px solid #28a745;
                                    padding: 10px;
                                    margin: 15px 0;
                                }
                                .return-link {
                                    display: inline-block;
                                    margin: 10px 0;
                                }
                            </style>
                        </head>
                        <body>
                            <h2>上传成功</h2>
                            <a href="/" class="return-link">返回上传页面</a>
                            <div class="transfer-stats">
                                <p>传输文件 ${totalFiles} 个，大小 ${totalSizeInfo}，用时 ${totalTime.toFixed(2)} 秒，速度 ${speedInfo}</p>
                            </div>
                            <div class="save-location">
                                <p>文件保存位置: <span id="save-directory">${document.getElementById('save-directory-placeholder') ? document.getElementById('save-directory-placeholder').textContent : '默认目录'}</span></p>
                            </div>
                            <div class="file-list">
                                <p>成功上传 ${totalFiles} 个文件到电脑:</p>
                                <ul id="file-list">
                                    ${uploadedFileNames.map(name => `<li>${name}</li>`).join('')}
                                </ul>
                            </div>
                        </body>
                        </html>
                    `;
                    onSuccess(successHtml);
                    return;
                }
                
                const file = files[index];
                resumeUpload(file,
                    function(percentComplete, speedInfo, sizeInfo) {
                        // 更新文件上传信息
                        const fileUploadedBytes = (percentComplete / 100) * fileUploadInfo[index].totalBytes;
                        fileUploadInfo[index].uploadedBytes = fileUploadedBytes;
                        
                        // 计算整体进度
                        let overallUploadedBytes = 0;
                        for (let i = 0; i < fileUploadInfo.length; i++) {
                            overallUploadedBytes += fileUploadInfo[i].uploadedBytes;
                        }
                        
                        // 更新已上传的总字节数
                        uploadedBytes = overallUploadedBytes;
                        
                        // 计算整体进度
                        const overallProgress = (overallUploadedBytes / totalBytes) * 100;
                        
                        // 格式化总体数据量显示
                        const uploadedSizeInfo = formatSize(overallUploadedBytes);
                        const totalSizeInfo = formatSize(totalBytes);
                        const overallSizeInfo = uploadedSizeInfo + '/' + totalSizeInfo;
                        
                        onProgress(overallProgress, speedInfo, overallSizeInfo);
                    },
                    function(responseText) {
                        // 单个文件上传完成
                        uploadedFileNames.push(file.name);
                        completedFiles++;
                        uploadNextFile(index + 1);
                    },
                    function(error) {
                        onError('文件 ' + file.name + ' 上传失败: ' + error);
                    }
                );
            }
            
            uploadNextFile(0);
        }
        
        // 断点续传功能实现
        function resumeUpload(file, onProgress, onSuccess, onError) {
            const chunkSize = 1024 * 1024; // 1MB chunks
            let start = 0;
            let uploaded = false; // 标记文件是否已完全上传
            
            // 传输速度计算相关变量
            let lastTime = Date.now();
            let lastLoaded = 0;
            let lastSpeedUpdate = 0; // 上次速度更新时间
            let speedInfo = ''; // 当前速度信息
            const totalBytes = file.size; // 文件总大小
            
            // 直接开始上传，不再检查文件是否存在
            uploadChunk();
            
            function uploadChunk() {
                const end = Math.min(start + chunkSize, file.size);
                const chunk = file.slice(start, end);
                
                const xhr = new XMLHttpRequest();
                
                // 监听上传进度
                xhr.upload.addEventListener('progress', function(e) {
                    if (e.lengthComputable) {
                        const totalLoaded = start + e.loaded;
                        const percentComplete = (totalLoaded / file.size) * 100;
                        
                        // 计算传输速度（每1000ms更新一次）
                        const now = Date.now();
                        const timeDiff = now - lastTime;
                        const bytesDiff = totalLoaded - lastLoaded;
                        
                        // 每1000ms更新一次速度显示
                        if (now - lastSpeedUpdate >= 1000) {
                            if (timeDiff > 0) {
                                const speed = bytesDiff / (timeDiff / 1000); // bytes per second
                                if (speed > 0) {
                                    // 格式化速度显示
                                    if (speed > 1024 * 1024) {
                                        speedInfo = (speed / (1024 * 1024)).toFixed(2) + ' MB/s';
                                    } else if (speed > 1024) {
                                        speedInfo = (speed / 1024).toFixed(2) + ' KB/s';
                                    } else {
                                        speedInfo = speed.toFixed(2) + ' B/s';
                                    }
                                } else {
                                    speedInfo = ''; // 速度为0时不显示
                                }
                            }
                            lastSpeedUpdate = now;
                        }
                        
                        // 更新上次记录的值
                        lastTime = now;
                        lastLoaded = totalLoaded;
                        
                        // 只传递速度信息，数据量信息由uploadFilesWithResume函数统一处理
                        onProgress(percentComplete, speedInfo, '');
                    }
                });
                
                xhr.onload = function() {
                    if (xhr.status === 200 || xhr.status === 201) {
                        if (end < file.size) {
                            // 还有更多数据需要上传
                            start = end;
                            uploadChunk();
                        } else {
                            // 上传完成
                            if (!uploaded) {  // 确保只调用一次onSuccess
                                uploaded = true;
                                // 上传完成时只传递速度信息为空，数据量信息由uploadFilesWithResume函数统一处理
                                onProgress(100, '', '');
                                onSuccess(xhr.responseText);
                            }
                        }
                    } else {
                        onError('上传失败 (' + xhr.status + ')');
                    }
                };
                
                xhr.onerror = function() {
                    onError('网络错误');
                };
                
                xhr.ontimeout = function() {
                    onError('上传超时');
                };
                
                const formData = new FormData();
                formData.append('files', chunk, file.name);
                
                xhr.open('POST', '/upload', true);
                xhr.timeout = 300000; // 5分钟超时
                
                // 如果不是从头开始上传，添加Content-Range头部
                if (start > 0) {
                    xhr.setRequestHeader('Content-Range', `bytes ${start}-${end-1}/${file.size}`);
                }
                
                xhr.send(formData);
            }
        }
        
    </script>
</body>
</html>''';

SUCCESS_HTML_TEMPLATE = '''<!DOCTYPE html>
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
        }
        .transfer-stats {
            background-color: #d1ecf1;
            border-left: 6px solid #0c5460;
            padding: 10px;
            margin: 15px 0;
            font-size: 14px;
        }
        .save-location {
            background-color: #fff3cd;
            border-left: 6px solid #ffc107;
            padding: 10px;
            margin: 15px 0;
            font-size: 14px;
        }
        .file-list {
            background-color: #d4edda;
            border-left: 6px solid #28a745;
            padding: 10px;
            margin: 15px 0;
        }
        ul {
            margin: 10px 0;
            padding-left: 20px;
        }
        a {
            color: #4CAF50;
            text-decoration: none;
        }
        a:hover {
            text-decoration: underline;
        }
        .return-link {
            display: inline-block;
            margin: 10px 0;
        }
    </style>
</head>
<body>
    <h2>上传成功</h2>
    <a href="/" class="return-link">返回上传页面</a>
    <div class="transfer-stats">
        <p>传输统计信息将在此处显示</p>
    </div>
    <div class="save-location">
        <p>文件保存位置: <span id="save-directory"></span></p>
    </div>
    <div class="file-list">
        <p>成功上传 <span id="file-count">0</span> 个文件到电脑:</p>
        <ul id="file-list"></ul>
    </div>
</body>
</html>'''

flask_app = Flask(__name__)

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
        # 检查是否存在密钥文件
        if os.path.exists(self.key_file):
            with open(self.key_file, 'rb') as f:
                return f.read()
        else:
            # 如果不存在密钥文件，则生成一个新的密钥
            key = Fernet.generate_key()
            # 将密钥保存到文件中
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
        
    def get_fixed_port_enabled(self):
        return self.config.get('fixed_port_enabled', False)
    
    def set_fixed_port_enabled(self, enabled):
        self.config['fixed_port_enabled'] = enabled
        self._save_config()
        
    def get_fixed_port(self):
        return self.config.get('fixed_port', 12345)
    
    def set_fixed_port(self, port):
        self.config['fixed_port'] = port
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
        
        # 使用内置的HTML模板
        html_content = MAIN_HTML_TEMPLATE
            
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
                # 保持原始文件名，不添加UUID前缀，这样断点续传才能正确识别同一文件
                filename = file.filename
                file_path = os.path.join(save_directory, filename)
                
                # 处理Content-Range头部以支持断点续传
                content_range = request.headers.get('Content-Range')
                if content_range and content_range.startswith('bytes '):
                    # 解析Content-Range头部，格式如"bytes 1000-2000/3000"
                    range_parts = content_range[6:].split('/')
                    range_part = range_parts[0]
                    total_size = int(range_parts[1]) if range_parts[1] != '*' else None
                    
                    start_byte = int(range_part.split('-')[0])
                    
                    # 如果是断点续传请求
                    mode = 'r+b' if os.path.exists(file_path) else 'wb'
                    with open(file_path, mode) as f:
                        if mode == 'r+b':
                            f.seek(start_byte)
                        f.write(file.read())
                        
                    # 只有当文件完全上传完成时才添加到saved_files并发送信号
                    # 这样可以确保只有在传输真正完成时才通知GUI
                    if total_size and os.path.getsize(file_path) >= total_size:
                        # 确保文件真正完整后再添加到saved_files列表
                        if file_path not in saved_files:
                            saved_files.append(file_path)
                            if app_instance:
                                # 只在传输完成时发送一次信号
                                app_instance.file_received_signal.emit(file_path)
                else:
                    # 即使没有Content-Range头部，也按断点续传方式处理
                    # 这样可以统一处理逻辑，确保所有文件都通过断点续传机制处理
                    mode = 'r+b' if os.path.exists(file_path) else 'wb'
                    with open(file_path, mode) as f:
                        f.write(file.read())
                    
                    # 对于没有Content-Range的文件，我们假设整个文件一次性传输完成
                    # 因此直接添加到saved_files并发送信号
                    if file_path not in saved_files:
                        saved_files.append(file_path)
                        if app_instance:
                            # 只在传输完成时发送一次信号
                            app_instance.file_received_signal.emit(file_path)
        
        # 如果是通过分块上传完成的，可能没有文件在request.files中
        # 这种情况下返回一个简单的成功响应
        if not files:
            return 'OK', 200
        
        # 计算传输统计信息
        total_files = len(saved_files)
        total_bytes = sum(os.path.getsize(file_path) for file_path in saved_files)
        
        def format_size(bytes):
            if bytes > 1024 * 1024:
                return f"{(bytes / (1024 * 1024)):.2f} MB"
            elif bytes > 1024:
                return f"{(bytes / 1024):.2f} KB"
            else:
                return f"{bytes} B"
                
        total_size_info = format_size(total_bytes)
        
        # 使用内置的成功页面模板
        success_html = SUCCESS_HTML_TEMPLATE
        
        save_directory = app_instance.save_directory if app_instance else os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
        success_html = success_html.replace(
            '<span id="save-directory"></span>', 
            f'<span id="save-directory">{save_directory}</span>'
        )
        
        success_html = success_html.replace(
            '<span id="file-count">0</span>', 
            f'<span id="file-count">{total_files}</span>'
        )
        
        file_list_html = ""
        for file_path in saved_files:
            filename = os.path.basename(file_path)
            file_list_html += f"<li>{filename}</li>"
        
        success_html = success_html.replace(
            '<ul id="file-list"></ul>', 
            f'<ul id="file-list">{file_list_html}</ul>'
        )
        
        # 添加传输统计信息
        transfer_stats_div = '<div class="transfer-stats">\n        <p>传输统计信息将在此处显示</p>\n    </div>'
        transfer_stats_html = f'<div class="transfer-stats">\n        <p>传输文件 {total_files} 个，大小 {total_size_info}，传输已完成</p>\n    </div>'
        success_html = success_html.replace(transfer_stats_div, transfer_stats_html)
        
        return success_html
    except Exception as e:
        return f"文件上传失败: {str(e)}", 500

@flask_app.route('/upload', methods=['HEAD'])
def upload_resume_check():
    """
    支持断点续传的HEAD请求处理
    返回当前已接收的文件大小信息
    """
    try:
        # 在实际实现中，需要根据特定文件名来检查已上传的部分
        # 这里返回一个通用的响应以表示服务器支持断点续传
        response_headers = {
            'Accept-Ranges': 'bytes',
            'Access-Control-Allow-Origin': '*',
            'Access-Control-Allow-Methods': 'GET, POST, HEAD, OPTIONS',
            'Access-Control-Allow-Headers': 'Content-Type, Content-Range, X-Requested-With'
        }
        
        return '', 200, response_headers
    except Exception as e:
        return f"检查上传状态失败: {str(e)}", 500

@flask_app.route('/upload_status/<filename>')
def upload_status(filename):
    """
    检查特定文件的上传状态，用于断点续传
    """
    try:
        # URL解码文件名
        import urllib.parse
        decoded_filename = urllib.parse.unquote(filename)
        
        save_directory = app_instance.save_directory if app_instance else os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
        file_path = os.path.join(save_directory, decoded_filename)
        
        if os.path.exists(file_path):
            # 文件已存在，返回已上传的字节数
            uploaded_bytes = os.path.getsize(file_path)
            file_size = os.path.getsize(file_path)
            response_headers = {
                'Content-Range': f'bytes 0-{uploaded_bytes-1}/{file_size}',
                'Accept-Ranges': 'bytes',
                'Content-Length': '0'
            }
            return '', 206, response_headers  # 206 Partial Content
        else:
            # 文件不存在
            return '', 404
    except Exception as e:
        return f"检查文件状态失败: {str(e)}", 500

@flask_app.route('/upload_complete', methods=['POST'])
def upload_complete():
    """
    处理上传完成的请求，返回成功页面
    """
    try:
        # 获取已上传的文件列表（从请求数据中获取）
        data = request.get_json()
        file_count = data.get('file_count', 1) if data else 1
        
        # 使用内置的成功页面模板
        success_html = SUCCESS_HTML_TEMPLATE
        
        save_directory = app_instance.save_directory if app_instance else os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
        success_html = success_html.replace(
            '<span id="save-directory"></span>', 
            f'<span id="save-directory">{save_directory}</span>'
        )
        
        success_html = success_html.replace(
            '<span id="file-count">0</span>', 
            f'<span id="file-count">{file_count}</span>'
        )
        
        # 如果有文件列表，则使用实际的文件名
        if data and 'files' in data:
            file_list_html = ""
            for filename in data['files']:
                file_list_html += f"<li>{filename}</li>"
            success_html = success_html.replace(
                '<ul id="file-list"></ul>', 
                f'<ul id="file-list">{file_list_html}</ul>'
            )
        else:
            success_html = success_html.replace(
                '<ul id="file-list"></ul>', 
                '<ul id="file-list"><li>文件上传已完成</li></ul>'
            )
            
        # 添加传输统计信息（如果没有则移除该部分）
        transfer_stats_div = '<div class="transfer-stats">\n        <p>传输统计信息将在此处显示</p>\n    </div>'
        if 'total_time' in data and 'total_size' in data and 'speed' in data:
            total_time = float(data['total_time'])
            total_size = data['total_size']
            speed = data['speed']
            transfer_stats_html = f'<div class="transfer-stats">\n        <p>传输文件 {file_count} 个，大小 {total_size}，用时 {total_time:.2f} 秒，速度 {speed}</p>\n    </div>'
            success_html = success_html.replace(transfer_stats_div, transfer_stats_html)
        else:
            success_html = success_html.replace(transfer_stats_div, '')
        
        return success_html
    except Exception as e:
        # 发生异常时返回一个简单的成功页面
        success_html = SUCCESS_HTML_TEMPLATE
        success_html = success_html.replace(
            '<span id="file-count">0</span>', 
            '<span id="file-count">文件</span>'
        )
        save_directory = app_instance.save_directory if app_instance else os.path.join(os.path.expanduser("~"), "Documents", "FileTransfer")
        success_html = success_html.replace(
            '<span id="save-directory"></span>', 
            f'<span id="save-directory">{save_directory}</span>'
        )
        success_html = success_html.replace(
            '<ul id="file-list"></ul>', 
            '<ul id="file-list"><li>文件上传已完成</li></ul>'
        )
        return success_html

@flask_app.route('/download_all')
def download_all():
    try:
        import zipfile
        import tempfile
        
        if not temp_share_folder or not os.path.exists(temp_share_folder):
            return "没有可下载的文件", 404
            
        files = os.listdir(temp_share_folder)
        if not files:
            return "没有可下载的文件", 404
            
        # 创建临时ZIP文件
        zip_fd, zip_path = tempfile.mkstemp(suffix='.zip')
        os.close(zip_fd)
        
        # 将所有文件打包成ZIP
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for filename in files:
                file_path = os.path.join(temp_share_folder, filename)
                if os.path.isfile(file_path):
                    # 在ZIP文件中保持文件名，不包含路径
                    zipf.write(file_path, filename)
        
        # 获取ZIP文件名（基于当前时间）
        import datetime
        zip_filename = f"files_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        
        return send_file(zip_path, as_attachment=True, download_name=zip_filename, mimetype='application/zip')
    except Exception as e:
        return f"打包下载失败: {str(e)}", 500
    finally:
        # 注意：由于send_file需要文件保持存在，我们不能在这里删除ZIP文件
        # 在实际应用中，你可能需要实现一个清理机制来定期删除临时ZIP文件
        pass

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
    def __init__(self, fixed_port=None):
        self.host = '0.0.0.0'
        self.port = fixed_port if fixed_port is not None else 0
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

# 添加支持拖放的文本框类
class DropTextEdit(QTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setReadOnly(True)
        self.normal_style = """
            font-size: 12px;
            selection-background-color: #4285f4;
            selection-color: white;
            background-color: #f8f9fa;
        """
        self.drag_enter_style = """
            font-size: 12px;
            selection-background-color: #4285f4;
            selection-color: white;
            background-color: #e3f2fd;
            border: 2px dashed #2196F3;
        """
        self.setStyleSheet(self.normal_style)
        
    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            self.setStyleSheet(self.drag_enter_style)
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)
            
    def dragLeaveEvent(self, event):
        self.setStyleSheet(self.normal_style)
        super().dragLeaveEvent(event)
            
    def dragMoveEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)
            
    def dropEvent(self, event: QDropEvent):
        self.setStyleSheet(self.normal_style)
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            file_paths = []
            for url in urls:
                if url.isLocalFile():
                    file_paths.append(url.toLocalFile())
            
            if file_paths:
                # 清除当前内容并添加新文件
                self.clear()
                for file_path in file_paths:
                    self.append(file_path)
                
                # 触发文件发送操作
                main_window = self.window()
                if hasattr(main_window, 'send_file_from_drop'):
                    main_window.send_file_from_drop(file_paths)
                
                event.acceptProposedAction()
        else:
            super().dropEvent(event)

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
        self.setGeometry(100, 100, 600, 650)  # 设置窗口默认高度为600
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
            QCheckBox {
                font-size: 12px;
                color: #333;
            }
        """)
        
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setSpacing(5)
        main_layout.setContentsMargins(10, 10, 10, 10)
        
        qr_group = QGroupBox("连接信息")
        qr_group.setFixedHeight(280)
        qr_layout = QHBoxLayout(qr_group)
        qr_layout.setSpacing(5)
        
        left_qr_layout = QVBoxLayout()
        left_qr_layout.setSpacing(2)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setStyleSheet("background-color: white; border-radius: 8px;")
        left_qr_layout.addWidget(self.qr_label)
        
        self.status_label = QLabel("正在生成QR码...")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("font-size: 12px; color: #666; background-color: white; padding: 8px; border-radius: 6px;")
        left_qr_layout.addWidget(self.status_label)
        
        # 添加固定端口设置
        port_layout = QHBoxLayout()
        self.fixed_port_checkbox = QCheckBox("使用固定端口")
        self.fixed_port_checkbox.setChecked(self.config_manager.get_fixed_port_enabled())
        self.fixed_port_checkbox.stateChanged.connect(self.on_fixed_port_changed)
        self.fixed_port_line_edit = QLineEdit()
        self.fixed_port_line_edit.setFixedWidth(80)
        self.fixed_port_line_edit.setText(str(self.config_manager.get_fixed_port()))
        self.fixed_port_line_edit.setEnabled(self.config_manager.get_fixed_port_enabled())
        self.fixed_port_line_edit.editingFinished.connect(self.on_fixed_port_edited)  # 添加这行
        port_layout.addWidget(self.fixed_port_checkbox)
        port_layout.addWidget(QLabel("端口号:"))
        port_layout.addWidget(self.fixed_port_line_edit)
        port_layout.addStretch()
        left_qr_layout.addLayout(port_layout)
        
        left_qr_layout.addStretch()
        
        right_qr_layout = QVBoxLayout()
        right_qr_layout.setSpacing(4)  # 从8减小到4，缩小一半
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
        receive_group = QGroupBox("接收文件")
        receive_layout = QVBoxLayout(receive_group)
        receive_layout.setSpacing(5)
        
        self.received_files_text = QTextEdit()
        self.received_files_text.setReadOnly(True)
        self.received_files_text.setStyleSheet("font-size: 11px;")
        
        # 创建保存目录设置的水平布局并放在文本框上方
        save_layout = QHBoxLayout()
        save_layout.setSpacing(5)
        dir_label = QLabel("保存目录:")
        dir_label.setStyleSheet("font-weight: bold; color: #333;")
        self.dir_line_edit = QLineEdit()
        self.dir_line_edit.setText(self.save_directory)
        self.browse_button = QPushButton("选择目录")
        self.browse_button.clicked.connect(self.browse_directory)
        self.open_dir_button = QPushButton("打开目录")
        self.open_dir_button.clicked.connect(self.open_save_directory)
        
        save_layout.addWidget(dir_label)
        save_layout.addWidget(self.dir_line_edit)
        save_layout.addWidget(self.browse_button)
        save_layout.addWidget(self.open_dir_button)
        
        receive_layout.addLayout(save_layout)
        receive_layout.addWidget(self.received_files_text)
        
        # 右侧区域 - 发送文件到手机
        send_group = QGroupBox("发送文件")
        send_layout = QVBoxLayout(send_group)
        send_layout.setSpacing(5)
        
        # 创建包含标签和按钮的水平布局
        send_label_layout = QHBoxLayout()
        send_label = QLabel("待发送的文件:")
        send_label.setStyleSheet("font-weight: bold; color: #333;")
        self.select_file_button = QPushButton("选择文件")
        self.select_file_button.clicked.connect(self.select_files)
        self.select_file_button.setFixedWidth(80)  # 设置按钮固定宽度
        send_label_layout.addWidget(send_label)
        send_label_layout.addWidget(self.select_file_button)
        send_label_layout.addStretch()  # 添加弹性空间将控件推到左侧
        send_layout.addLayout(send_label_layout)
        
        self.sent_files_text = DropTextEdit()
        # 设置文本框支持高亮显示
        self.sent_files_text.setStyleSheet("""
            font-size: 12px;
            selection-background-color: #4285f4;
            selection-color: white;
            background-color: #f8f9fa;
        """)
        self.sent_files_text.setPlaceholderText("拖拽文件到这里或点击上方\"选择文件\"按钮来选择要发送的文件")
        send_layout.addWidget(self.sent_files_text)
        
        self.send_progress_bar = QProgressBar()
        self.send_progress_bar.setVisible(False)
        send_layout.addWidget(self.send_progress_bar)
        
        # 添加高亮显示的提示标签
        self.send_files_tip_label = QLabel()
        self.send_files_tip_label.setText("文件已准备就绪，请刷新网页下载")
        self.send_files_tip_label.setStyleSheet("""
            background-color: #e7f3ff;
            border: 2px solid #2196F3;
            border-radius: 6px;
            padding: 8px;
            font-weight: bold;
            color: #000000;
            font-size: 12px;
        """)
        self.send_files_tip_label.setWordWrap(True)
        self.send_files_tip_label.setVisible(False)  # 初始隐藏
        send_layout.addWidget(self.send_files_tip_label)
                   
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
        self.status_label.setText(f"扫描QR码或在浏览器中访问: \n{connection_url}")
        
        self.service_status_label.setText("服务已启动")
        self.service_status_label.setStyleSheet("color: green")
        self.connection_status_label.setText("等待连接...")
        self.connection_status_label.setStyleSheet("color: blue")
        
    def _get_local_ip(self):
        local_ip = None
        
        # 直接使用备用方法获取IP地址，移除netifaces库的依赖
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
            
    def on_fixed_port_changed(self, state):
        """当固定端口复选框状态改变时调用"""
        is_checked = state == Qt.Checked
        self.fixed_port_line_edit.setEnabled(is_checked)
        self.config_manager.set_fixed_port_enabled(is_checked)
        
        # 如果启用固定端口，保存当前端口号
        if is_checked:
            try:
                port = int(self.fixed_port_line_edit.text())
                self.config_manager.set_fixed_port(port)
            except ValueError:
                pass  # 保持原有端口号
        
        # 重启服务器以应用更改
        self.restart_server()
        
    def on_fixed_port_edited(self):
        """当固定端口输入框编辑完成时调用"""
        if self.fixed_port_checkbox.isChecked():
            try:
                port = int(self.fixed_port_line_edit.text())
                if 1 <= port <= 65535:
                    self.config_manager.set_fixed_port(port)
                    # 重启服务器以应用更改
                    self.restart_server()
                else:
                    QMessageBox.warning(self, "无效端口", "端口号必须在1-65535之间")
                    self.fixed_port_line_edit.setText(str(self.config_manager.get_fixed_port()))
            except ValueError:
                QMessageBox.warning(self, "无效端口", "请输入有效的端口号")
                self.fixed_port_line_edit.setText(str(self.config_manager.get_fixed_port()))
        
    def restart_server(self):
        """重启服务器以应用端口设置"""
        # 停止当前服务器
        self.server.stop_server()
        
        # 启动新服务器
        self.start_server_thread()
        
    def start_server_thread(self):
        # 检查是否启用固定端口
        fixed_port = None
        if self.config_manager.get_fixed_port_enabled():
            try:
                fixed_port = int(self.fixed_port_line_edit.text())
                self.config_manager.set_fixed_port(fixed_port)
            except ValueError:
                # 如果端口号无效，使用默认端口12345
                fixed_port = 12345
                self.fixed_port_line_edit.setText(str(fixed_port))
                self.config_manager.set_fixed_port(fixed_port)
        
        # 重新创建服务器实例
        self.server = FileTransferServer(fixed_port)
        
        self.server_thread = threading.Thread(target=self.run_server)
        self.server_thread.daemon = True
        self.server_thread.start()
        
    def run_server(self):
        global app_instance
        app_instance = self
        
        # 设置服务器端口
        if self.config_manager.get_fixed_port_enabled():
            try:
                port = int(self.fixed_port_line_edit.text())
                if 1024 <= port <= 65535:
                    self.server.port = port
                    self.config_manager.set_fixed_port(port)
                else:
                    self.server.port = 0  # 使用随机端口
            except ValueError:
                self.server.port = 0  # 使用随机端口
        else:
            self.server.port = 0  # 使用随机端口
            
        if self.server.start_server():
            QTimer.singleShot(0, self.update_qr_code)
            
            self.service_status_label.setText("服务运行中")
            self.service_status_label.setStyleSheet("color: green")
            self.connection_established_signal.emit()
                    
    def select_files(self):
        file_paths, _ = QFileDialog.getOpenFileNames(self, "选择要发送的文件")
        if file_paths:
            self.sent_files_text.clear()
            for file_path in file_paths:
                self.sent_files_text.append(file_path)
            # 用户选择文件后自动执行发送操作
            self.send_file()
                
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
            
            send_thread = threading.Thread(target=self.send_files_thread, args=(file_paths,))
            send_thread.daemon = True
            send_thread.start()
            
    def send_file_from_drop(self, file_paths):
        """处理从拖放操作添加的文件"""
        if file_paths:
            self.send_progress_bar.setVisible(True)
            self.send_progress_bar.setRange(0, len(file_paths))
            self.send_progress_bar.setValue(0)
            
            self.select_file_button.setEnabled(False)
            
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
                message = f"已成功发送 {success_count} 个文件"
                if success_count < len(file_paths):
                    message += f"（共{len(file_paths)}个文件）"
                    
                QTimer.singleShot(0, lambda: self.show_simple_message(message))
            else:
                QTimer.singleShot(0, lambda: self.show_simple_message("发送文件失败"))
                
        except Exception as e:
            print(f"发送文件时出错: {e}")
            QTimer.singleShot(0, lambda: self.show_simple_message(f"发送失败: {str(e)}"))
        finally:
            QTimer.singleShot(0, self.finish_send_with_checkmark)
                                
    def finish_send_with_checkmark(self):
        # 在文件列表前添加绿色对勾并提示用户刷新网页
        text_content = self.sent_files_text.toPlainText()
        if text_content:
            file_paths = text_content.split('\n')
            self.sent_files_text.clear()
            for file_path in file_paths:
                if file_path.strip():
                    self.sent_files_text.append(f"✓ {file_path.strip()}")
        
        QTimer.singleShot(0, lambda: self.select_file_button.setEnabled(True))
        QTimer.singleShot(0, lambda: self.send_progress_bar.setVisible(False))
        # 显示提示信息，让用户知道需要刷新网页，并且不自动消失
        QTimer.singleShot(100, lambda: self.show_ready_message())
    
    
    def show_ready_message(self):
        """显示文件已准备好的高亮提示信息"""
        self.send_files_tip_label.setVisible(True)
        
    def show_simple_message(self, message="文件已准备就绪，请刷新网页下载文件"):
        self.statusBar().showMessage(message, 0)
    
    def on_file_received(self, file_path):
        if not os.path.exists(file_path):
            return
            
        filename = os.path.basename(file_path)
        
        if not hasattr(self, '_notified_files'):
            self._notified_files = set()
            
        if filename in self._notified_files:
            return
            
        expected_size = getattr(self, '_expected_file_sizes', {}).get(filename)
        
        if expected_size is not None:
            actual_size = os.path.getsize(file_path)
            if actual_size >= expected_size:
                self.received_files_text.append(f"✓ 已接收: {filename}")
                self._notified_files.add(filename)
                if hasattr(self, '_expected_file_sizes'):
                    self._expected_file_sizes.pop(filename, None)
        else:
            file_size = os.path.getsize(file_path)
            if file_size > 0:
                self.received_files_text.append(f"✓ 已接收: {filename}")
                self._notified_files.add(filename)
    
    def set_expected_file_size(self, filename, size):
        if not hasattr(self, '_expected_file_sizes'):
            self._expected_file_sizes = {}
        self._expected_file_sizes[filename] = size
    
    def clear_notified_files(self):
        if hasattr(self, '_notified_files'):
            self._notified_files.clear()
    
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