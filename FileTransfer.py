import sys
import os
import socket
import threading
import json
import qrcode
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QPushButton, QLabel, QFileDialog, QTextEdit, QLineEdit, 
                             QGroupBox, QMessageBox, QProgressBar, QCheckBox)
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QPixmap, QDragEnterEvent, QDropEvent
import io
import tempfile
import shutil
import time
import zipfile
import datetime
from flask import Flask, request, send_file, jsonify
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
        /* 标签页样式 */
        .tab {
            overflow: hidden;
            border: 1px solid #ccc;
            background-color: #f1f1f1;
            border-radius: 4px 4px 0 0;
        }
        .tab button {
            background-color: inherit;
            float: left;
            border: none;
            outline: none;
            cursor: pointer;
            padding: 14px 16px;
            transition: 0.3s;
            font-size: 16px;
        }
        .tab button:hover {
            background-color: #ddd;
        }
        .tab button.active {
            background-color: #ccc;
        }
        .tabcontent {
            display: none;
            padding: 6px 12px;
            border: 1px solid #ccc;
            border-top: none;
            border-radius: 0 0 4px 4px;
            animation: fadeEffect 0.5s;
        }
        @keyframes fadeEffect {
            from {opacity: 0;}
            to {opacity: 1;}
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
            margin-top: 5px;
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
            width: 100%;
            text-align: center;
        }
        .progress-info-top {
            overflow: hidden;
            margin-bottom: 5px;
        }
        .progress-info {
            overflow: hidden;
            margin-top: 5px;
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
    
    <!-- 标签页导航 -->
    <div class="tab">
        <button class="tablinks" onclick="openTab(event, 'Upload')" id="defaultOpen">上传文件</button>
        <button class="tablinks" onclick="openTab(event, 'Download')">下载文件</button>
    </div>
    
    <!-- 上传文件标签页内容 -->
    <div id="Upload" class="tabcontent">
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
    </div>
    
    <!-- 下载文件标签页内容 -->
    <div id="Download" class="tabcontent">
        <div class="download-section">
            <h3>从电脑下载文件</h3>
            <!-- 可下载文件列表将在这里插入 -->
            <div id="shared-files-content"></div>
            
            <!-- 下载进度提示 -->
            <div id="downloadProgressContainer" class="progress" style="display: none;">
                <div class="progress-info-top">
                    <div id="downloadSizeText" style="float: left;"></div>
                    <div id="downloadSpeedText" style="float: right;"></div>
                    <div style="clear: both;"></div>
                </div>
                <div class="progress-bar">
                    <div id="downloadProgressFill" class="progress-fill"></div>
                    <div id="downloadProgressText" class="progress-text">
                        <span id="downloadPercent">准备中...</span>
                    </div>
                </div>
                <div class="progress-info-bottom" style="text-align: center; margin-top: 5px;">
                    <div id="downloadStatusText">已成功请求资源，请等待下载准备</div>
                </div>
            </div>
            
            <hr>
            <input type="submit" id="downloadAllButton" value="全部下载">
            <p><small>tips:点击按钮，全部文件将形成1个压缩包</small></p>
        </div>
    </div>
    
    <script>
        // 标签页切换功能
        function openTab(evt, tabName) {
            var i, tabcontent, tablinks;
            tabcontent = document.getElementsByClassName("tabcontent");
            for (i = 0; i < tabcontent.length; i++) {
                tabcontent[i].style.display = "none";
            }
            tablinks = document.getElementsByClassName("tablinks");
            for (i = 0; i < tablinks.length; i++) {
                tablinks[i].className = tablinks[i].className.replace(" active", "");
            }
            document.getElementById(tabName).style.display = "block";
            evt.currentTarget.className += " active";
            
            // 当切换到下载标签页时，刷新文件列表
            if (tabName === 'Download') {
                refreshSharedFiles();
            }
        }
        
        // 默认打开第一个标签页
        document.getElementById("defaultOpen").click();
        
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
        
        // 添加页面可见性检测和动态刷新功能
        let downloadTabLoaded = false;
        
        // 当用户切换到下载标签页时，动态刷新文件列表
        function refreshSharedFiles() {
            // 只在下载标签页可见时刷新
            if (document.getElementById('Download').style.display === 'block') {
                fetch('/api/shared_files')
                    .then(response => response.json())
                    .then(data => {
                        const sharedFilesContent = document.getElementById('shared-files-content');
                        if (data.files && data.files.length > 0) {
                            let fileItems = '';
                            data.files.forEach(file => {
                                // 注意：这里使用的是已经编码过的URL，但显示的文件名应该是原始文件名
                                fileItems += `<li><a href="${file.download_link}" download="${file.name}" class="download-link" data-filename="${file.name}" data-url="${file.download_link}">${file.name}</a></li>`;
                            });
                            sharedFilesContent.innerHTML = '<ul>' + fileItems + '</ul>';
                            
                            // 为每个下载链接添加点击事件监听器
                            document.querySelectorAll('.download-link').forEach(link => {
                                link.addEventListener('click', function(e) {
                                    e.preventDefault();
                                    // 显示下载进度提示并开始下载
                                    downloadFileWithProgress(this.getAttribute('data-url'), this.getAttribute('data-filename'));
                                });
                            });
                        } else {
                            sharedFilesContent.innerHTML = '<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>';
                        }
                    })
                    .catch(error => {
                        console.error('获取文件列表失败:', error);
                        // 即使出错也显示提示信息
                        const sharedFilesContent = document.getElementById('shared-files-content');
                        sharedFilesContent.innerHTML = '<p>当前没有可下载的文件，请先在电脑端选择文件发送</p>';
                    });
            }
        }
        
        // 显示下载进度提示
        function showDownloadProgress(filename) {
            // 隐藏文件列表
            document.getElementById('shared-files-content').style.display = 'none';
            
            // 显示下载进度条
            const progressContainer = document.getElementById('downloadProgressContainer');
            progressContainer.style.display = 'block';
            
            // 设置进度条文本
            const percentText = document.getElementById('downloadPercent');
            const statusText = document.getElementById('downloadStatusText');
            const sizeText = document.getElementById('downloadSizeText');
            const speedText = document.getElementById('downloadSpeedText');
            
            percentText.textContent = '准备中...';
            statusText.textContent = `已成功请求资源 "${filename}"，请等待下载准备`;
            sizeText.textContent = '';
            speedText.textContent = '';
            
            // 重置进度条
            document.getElementById('downloadProgressFill').style.width = '0%';
        }
        
        // 使用XMLHttpRequest下载文件并跟踪进度
        function downloadFileWithProgress(url, filename) {
            // 显示下载进度提示
            showDownloadProgress(filename);
            
            // 创建XMLHttpRequest对象
            const xhr = new XMLHttpRequest();
            
            // 设置响应类型为blob以处理文件下载
            xhr.responseType = 'blob';
            
            // 初始化传输速度计算相关变量
            let startTime = Date.now();
            let lastLoaded = 0;
            let lastTime = startTime;
            let lastSpeedUpdate = startTime; // 上次速度更新时间
            let speedText = '';
            let sizeText = '';
            
            // 监听下载进度
            xhr.addEventListener('progress', function(event) {
                if (event.lengthComputable) {
                    const loaded = event.loaded;
                    const total = event.total;
                    const percentComplete = (loaded / total) * 100;
                    
                    // 计算传输速度（每1000ms更新一次）
                    const now = Date.now();
                    const timeDiff = (now - lastTime) / 1000; // 转换为秒
                    const bytesDiff = loaded - lastLoaded;
                    
                    // 每1000ms更新一次速度显示
                    if (now - lastSpeedUpdate >= 1000) {
                        if (timeDiff > 0) {
                            const speed = bytesDiff / timeDiff; // bytes per second
                            if (speed > 0) {
                                // 格式化速度显示
                                if (speed > 1024 * 1024) {
                                    speedText = (speed / (1024 * 1024)).toFixed(2) + ' MB/s';
                                } else if (speed > 1024) {
                                    speedText = (speed / 1024).toFixed(2) + ' KB/s';
                                } else {
                                    speedText = speed.toFixed(2) + ' B/s';
                                }
                            } else {
                                speedText = '';
                            }
                        }
                        lastSpeedUpdate = now;
                    }
                    
                    // 格式化数据量显示
                    function formatSize(bytes) {
                        if (bytes > 1024 * 1024) {
                            return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
                        } else if (bytes > 1024) {
                            return (bytes / 1024).toFixed(2) + ' KB';
                        } else {
                            return bytes + ' B';
                        }
                    }
                    
                    const loadedSize = formatSize(loaded);
                    const totalSize = formatSize(total);
                    sizeText = loadedSize + '/' + totalSize;
                    
                    // 更新进度条
                    document.getElementById('downloadProgressFill').style.width = percentComplete + '%';
                    document.getElementById('downloadPercent').textContent = Math.round(percentComplete) + '%';
                    
                    // 更新状态文本
                    const statusText = document.getElementById('downloadStatusText');
                    statusText.textContent = `正在下载 "${filename}"...`;
                    
                    // 更新数据量和速度显示
                    document.getElementById('downloadSizeText').textContent = sizeText;
                    document.getElementById('downloadSpeedText').textContent = speedText;
                    
                    // 更新上次记录的值
                    lastLoaded = loaded;
                    lastTime = now;
                }
            });
            
            // 监听下载完成事件
            xhr.addEventListener('load', function() {
                if (xhr.status === 200) {
                    // 下载成功，创建下载链接并触发下载
                    const blob = xhr.response;
                    const downloadUrl = window.URL.createObjectURL(blob);
                    const link = document.createElement('a');
                    link.href = downloadUrl;
                    link.download = filename;
                    document.body.appendChild(link);
                    link.click();
                    document.body.removeChild(link);
                    window.URL.revokeObjectURL(downloadUrl);
                    
                    // 更新状态文本
                    document.getElementById('downloadPercent').textContent = '100%';
                    document.getElementById('downloadStatusText').textContent = `文件 "${filename}" 下载完成`;
                    document.getElementById('downloadSizeText').textContent = '';
                    document.getElementById('downloadSpeedText').textContent = '';
                    
                    // 延迟恢复文件列表显示
                    setTimeout(() => {
                        document.getElementById('downloadProgressContainer').style.display = 'none';
                        document.getElementById('shared-files-content').style.display = 'block';
                    }, 1000);
                } else {
                    // 下载失败
                    document.getElementById('downloadStatusText').textContent = `下载失败: ${xhr.status} ${xhr.statusText}`;
                    document.getElementById('downloadSizeText').textContent = '';
                    document.getElementById('downloadSpeedText').textContent = '';
                    setTimeout(() => {
                        document.getElementById('downloadProgressContainer').style.display = 'none';
                        document.getElementById('shared-files-content').style.display = 'block';
                    }, 2000);
                }
            });
            
            // 监听下载错误事件
            xhr.addEventListener('error', function() {
                document.getElementById('downloadStatusText').textContent = '下载过程中发生错误';
                document.getElementById('downloadSizeText').textContent = '';
                document.getElementById('downloadSpeedText').textContent = '';
                setTimeout(() => {
                    document.getElementById('downloadProgressContainer').style.display = 'none';
                    document.getElementById('shared-files-content').style.display = 'block';
                }, 2000);
            });
            
            // 发送请求
            xhr.open('GET', url);
            xhr.send();
        }
        
        // 监听页面可见性变化
        document.addEventListener('visibilitychange', function() {
            if (!document.hidden) {
                // 页面变为可见时刷新文件列表
                refreshSharedFiles();
            }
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
            
            // 显示下载进度提示
            showDownloadProgress('全部文件.zip');
            
            // 延迟开始下载，让用户看到提示信息
            setTimeout(() => {
                downloadFileWithProgress('/download_all', '全部文件.zip');
            }, 500);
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
pending_files = {}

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
        # 使用pending_files而不是temp_share_folder来显示文件列表
        global pending_files
        if pending_files:
            file_list_items = []
            # 对文件名进行URL编码
            from urllib.parse import quote
            for filename in pending_files.keys():
                # URL编码文件名
                encoded_filename = quote(filename.encode('utf-8'))
                if local_ip and port:
                    download_link = f"http://{local_ip}:{port}/download/{encoded_filename}"
                else:
                    download_link = f"/download/{encoded_filename}"
                file_list_items.append(f'<li><a href="{download_link}" download="{filename}">{filename}</a></li>')
            
            if file_list_items:
                shared_files_list = "<ul>" + "".join(file_list_items) + "</ul>"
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

@flask_app.route('/download_all')
def download_all():
    try:
        global pending_files
        if not pending_files:
            return "没有可下载的文件", 404
            
        # 创建临时ZIP文件
        zip_fd, zip_path = tempfile.mkstemp(suffix='.zip')
        os.close(zip_fd)
        
        # 将所有文件打包成ZIP
        file_count = 0
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for filename, file_path in pending_files.items():
                if os.path.exists(file_path) and os.path.isfile(file_path):
                    # 在ZIP文件中保持文件名，不包含路径
                    zipf.write(file_path, filename)
                    file_count += 1
        
        # 检查是否有文件被添加到ZIP中
        if file_count == 0:
            # 清理临时文件
            try:
                os.remove(zip_path)
            except:
                pass
            return "没有可下载的文件", 404
            
        # 获取ZIP文件名（基于当前时间）
        zip_filename = f"files_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        
        # 获取文件大小（在文件创建后）
        file_size = os.path.getsize(zip_path)
        
        def generate():
            with open(zip_path, 'rb') as f:
                while True:
                    chunk = f.read(8192)  # 8KB chunks
                    if not chunk:
                        break
                    yield chunk
            # 删除临时文件
            try:
                os.remove(zip_path)
            except:
                pass
        
        # 正确处理包含非ASCII字符的ZIP文件名
        from urllib.parse import quote
        encoded_filename = quote(zip_filename.encode('utf-8'))
        disposition = f"attachment; filename*=UTF-8''{encoded_filename}"
        
        response = flask_app.response_class(
            generate(),
            mimetype='application/zip',
            headers={
                'Content-Disposition': disposition,
                'Content-Length': str(file_size)
            }
        )
        return response
    except Exception as e:
        # 添加详细的错误日志
        import traceback
        error_details = traceback.format_exc()
        print(f"打包下载失败: {str(e)}")
        print(f"详细错误信息:\n{error_details}")
        return f"打包下载失败: {str(e)}", 500

@flask_app.route('/download/<filename>')
def download_file(filename):
    try:
        global pending_files
        if filename in pending_files:
            file_path = pending_files[filename]
            # 添加详细的日志信息用于调试
            print(f"尝试下载文件: {filename}")
            print(f"文件路径: {file_path}")
            print(f"文件是否存在: {os.path.exists(file_path)}")
            print(f"是否为文件: {os.path.isfile(file_path)}")
            
            if os.path.exists(file_path) and os.path.isfile(file_path):
                # 获取文件大小
                file_size = os.path.getsize(file_path)
                
                def generate():
                    with open(file_path, 'rb') as f:
                        while True:
                            chunk = f.read(8192)  # 8KB chunks
                            if not chunk:
                                break
                            yield chunk
                
                # 正确处理包含非ASCII字符的文件名
                from urllib.parse import quote
                encoded_filename = quote(filename.encode('utf-8'))
                disposition = f"attachment; filename*=UTF-8''{encoded_filename}"
                
                response = flask_app.response_class(
                    generate(),
                    mimetype='application/octet-stream',
                    headers={
                        'Content-Disposition': disposition,
                        'Content-Length': str(file_size)
                    }
                )
                return response
            else:
                return f"文件不存在或已被删除: {filename} (路径: {file_path})", 404
        
        # 文件名不在pending_files中
        print(f"请求的文件名 {filename} 不在 pending_files 中")
        print(f"当前 pending_files 内容: {pending_files}")
        return "文件不存在", 404
    except Exception as e:
        error_msg = f"文件下载失败: {str(e)}"
        print(error_msg)
        return error_msg, 500

@flask_app.route('/heartbeat', methods=['POST'])
def heartbeat():
    client_ip = request.remote_addr
    device_last_seen[client_ip] = time.time()
    return jsonify({"status": "ok"})

@flask_app.route('/disconnect', methods=['POST'])
def disconnect():
    try:
        client_ip = request.remote_addr
        if client_ip in device_last_seen:
            del device_last_seen[client_ip]
        return '', 200
    except Exception as e:
        print(f"处理断开连接时出错: {e}")
        return '', 500


@flask_app.route('/api/shared_files')
def shared_files():
    try:
        files_data = []
        local_ip = None
        port = None
        
        if app_instance:
            local_ip = app_instance._get_local_ip()
            port = app_instance.server.port
            
        # 使用pending_files而不是temp_share_folder来获取文件列表
        global pending_files
        if pending_files:
            # 对文件名进行URL编码
            from urllib.parse import quote
            for filename in pending_files.keys():
                # URL编码文件名
                encoded_filename = quote(filename.encode('utf-8'))
                if local_ip and port:
                    download_link = f"http://{local_ip}:{port}/download/{encoded_filename}"
                else:
                    download_link = f"/download/{encoded_filename}"
                files_data.append({
                    'name': filename,
                    'download_link': download_link
                })
        
        return jsonify({'files': files_data})
    except Exception as e:
        print(f"获取共享文件列表时出错: {e}")
        return jsonify({'files': []}), 500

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
        self.setWindowTitle("局域网文件传输工具 By:xianyuwangyou@52pojie.cn")
        self.setGeometry(100, 100, 600, 650)
        self.setFixedWidth(600)
        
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
        main_layout.setSpacing(1)
        main_layout.setContentsMargins(10, 3, 10, 10)
        
        qr_group = QGroupBox("连接信息")
        qr_group.setFixedHeight(280)
        qr_layout = QHBoxLayout(qr_group)
        qr_layout.setSpacing(1)
        
        left_qr_layout = QVBoxLayout()
        left_qr_layout.setSpacing(1)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setStyleSheet("background-color: white; border-radius: 8px;")
        left_qr_layout.addWidget(self.qr_label)
        
        self.status_label = QLabel("正在生成QR码...")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("font-size: 12px; color: #666; background-color: white; padding: 8px; border-radius: 6px;")
        self.status_label.setTextFormat(Qt.RichText)
        self.status_label.setOpenExternalLinks(False)
        left_qr_layout.addWidget(self.status_label)
        
        # 添加固定端口设置
        port_layout = QHBoxLayout()
        port_layout.addStretch()
        self.fixed_port_checkbox = QCheckBox("使用固定端口")
        self.fixed_port_checkbox.setChecked(self.config_manager.get_fixed_port_enabled())
        self.fixed_port_checkbox.stateChanged.connect(self.on_fixed_port_changed)
        self.fixed_port_line_edit = QLineEdit()
        self.fixed_port_line_edit.setFixedWidth(80)
        self.fixed_port_line_edit.setText(str(self.config_manager.get_fixed_port()))
        self.fixed_port_line_edit.setEnabled(self.config_manager.get_fixed_port_enabled())
        self.fixed_port_line_edit.editingFinished.connect(self.on_fixed_port_edited)
        port_layout.addWidget(self.fixed_port_checkbox)
        port_layout.addWidget(QLabel("端口号:"))
        port_layout.addWidget(self.fixed_port_line_edit)
        port_layout.addStretch()
        left_qr_layout.addLayout(port_layout)
        
        left_qr_layout.addStretch()
        
        right_qr_layout = QVBoxLayout()
        right_qr_layout.setSpacing(4)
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
        self.connected_devices_text.setMaximumHeight(300)
        self.connected_devices_text.setStyleSheet("font-size: 11px;")
        right_qr_layout.addWidget(self.connected_devices_text)
        right_qr_layout.addStretch()
        
        qr_layout.addLayout(left_qr_layout)
        qr_layout.addLayout(right_qr_layout)
        
        # 文件传输区域
        transfer_group = QGroupBox("文件传输")
        transfer_layout = QHBoxLayout(transfer_group)
        transfer_layout.setSpacing(5)
        
        # 左侧接收文件
        receive_layout = QVBoxLayout()
        receive_layout.setSpacing(1)
        
        self.received_files_text = QTextEdit()
        self.received_files_text.setReadOnly(True)
        self.received_files_text.setStyleSheet("font-size: 11px;")
        
        # 创建保存目录设置的水平布局并放在文本框上方
        save_layout = QHBoxLayout()
        save_layout.setSpacing(1)
        dir_label = QLabel("保存到")
        dir_label.setStyleSheet("font-weight: bold; color: #333;")
        self.dir_line_edit = QLineEdit()
        self.dir_line_edit.setText(self.save_directory)
        self.browse_button = QPushButton("浏览")
        self.browse_button.clicked.connect(self.browse_directory)
        self.open_dir_button = QPushButton("打开")
        self.open_dir_button.clicked.connect(self.open_save_directory)
        
        save_layout.addWidget(dir_label)
        save_layout.addWidget(self.dir_line_edit)
        save_layout.addWidget(self.browse_button)
        save_layout.addWidget(self.open_dir_button)
        
        receive_layout.addLayout(save_layout)
        receive_layout.addWidget(self.received_files_text)
        
        # 右侧区域 - 发送文件到手机
        send_layout = QVBoxLayout()
        send_layout.setSpacing(1)
        
        # 创建包含标签和按钮的水平布局
        send_label_layout = QHBoxLayout()
        send_label_layout.setSpacing(4)
        send_label = QLabel("待发送的文件:")
        send_label.setStyleSheet("font-weight: bold; color: #333;")
        self.select_file_button = QPushButton("选择")
        self.select_file_button.clicked.connect(self.select_files)
        self.select_file_button.setFixedWidth(80)
        self.remove_file_button = QPushButton("清空")
        self.remove_file_button.clicked.connect(self.clear_sent_files)
        self.remove_file_button.setFixedWidth(80)
        send_label_layout.addWidget(send_label)
        send_label_layout.addWidget(self.select_file_button)
        send_label_layout.addWidget(self.remove_file_button)
        send_label_layout.addStretch()
        send_layout.addLayout(send_label_layout)
        
        self.sent_files_text = DropTextEdit()
        self.sent_files_text.setStyleSheet("""
            font-size: 12px;
            selection-background-color: #4285f4;
            selection-color: white;
            background-color: #f8f9fa;
        """)
        self.sent_files_text.setPlaceholderText("拖拽文件到这里或点击上方\"选择文件\"按钮来选择要发送的文件")
        send_layout.addWidget(self.sent_files_text)
        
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
        self.send_files_tip_label.setVisible(False)
        send_layout.addWidget(self.send_files_tip_label)
                   
        # 将左右两个功能区域添加到主布局中，并确保宽度为1:1
        left_widget = QWidget()
        left_widget.setLayout(receive_layout)
        right_widget = QWidget()
        right_widget.setLayout(send_layout)
        transfer_layout.addWidget(left_widget, 1)  
        transfer_layout.addWidget(right_widget, 1)  
        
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
        
        # 设置带样式的URL文本
        styled_url = f'<span style="color: blue; text-decoration: underline; font-weight: bold;">{connection_url}</span>'
        self.status_label.setText(f"扫描QR码或使用浏览器访问:<br>{styled_url}")
        self.status_label.setToolTip("点击复制URL到剪贴板")
        self.status_label.setCursor(Qt.PointingHandCursor)
        # 保存URL以便在点击时使用
        self.connection_url = connection_url
        # 连接鼠标点击事件
        self.status_label.mousePressEvent = self.on_status_label_clicked
        
        self.service_status_label.setText("服务已启动")
        self.service_status_label.setStyleSheet("color: green")
        self.connection_status_label.setText("等待连接...")
        self.connection_status_label.setStyleSheet("color: blue")
        
    def on_status_label_clicked(self, event):
        """处理状态标签点击事件，复制URL到剪贴板"""
        clipboard = QApplication.clipboard()
        clipboard.setText(self.connection_url)
        # 使用状态栏显示提示信息，而不是弹窗
        self.statusBar().showMessage("已复制到剪贴板", 3000)  # 显示3秒
        
    def _get_local_ip(self):
        local_ip = None
        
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
            # 保留现有文件并追加新文件，而不是清空后添加
            current_text = self.sent_files_text.toPlainText()
            for file_path in file_paths:
                # 检查文件是否已经存在于列表中，避免重复添加
                if file_path not in current_text:
                    self.sent_files_text.append(file_path)
            # 用户选择文件后自动执行发送操作
            self.send_file()
            
    def clear_sent_files(self):
        """清空待发送文件列表"""
        reply = QMessageBox.question(self, '确认清空', 
                                   '确定要清空所有待发送的文件吗？',
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        
        if reply == QMessageBox.Yes:
            self.sent_files_text.clear()
            # 添加占位符项
            self.sent_files_text.setPlaceholderText("拖拽文件到这里或点击上方\"选择文件\"按钮来选择要发送的文件")
            # 隐藏文件准备就绪的通知
            self.send_files_tip_label.setVisible(False)
            
            # 清空pending_files字典，确保网页端刷新时显示为空
            global pending_files
            pending_files.clear()
            
            # 主动通知所有连接的客户端刷新文件列表
            self.notify_clients_refresh()

    def notify_clients_refresh(self):
        """通知所有连接的客户端刷新文件列表"""
        pass

    def send_file_from_drop(self, file_paths):
        """处理从拖放操作添加的文件"""
        if file_paths:
            # 移除对 send_progress_bar 的引用，因为已经移除了这个控件
            # self.send_progress_bar.setVisible(True)
            # self.send_progress_bar.setRange(0, len(file_paths))
            # self.send_progress_bar.setValue(0)
            
            self.select_file_button.setEnabled(False)
            
            send_thread = threading.Thread(target=self.send_files_thread, args=(file_paths,))
            send_thread.daemon = True
            send_thread.start()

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
            self.select_file_button.setEnabled(False)
            
            send_thread = threading.Thread(target=self.send_files_thread, args=(file_paths,))
            send_thread.daemon = True
            send_thread.start()
    
    def send_files_thread(self, file_paths):
        try:
            global pending_files
            # 清空之前的待发送文件列表
            pending_files.clear()
            
            # 将文件路径添加到待发送列表
            success_count = 0
            for file_path in file_paths:
                if not os.path.exists(file_path):
                    print(f"文件不存在: {file_path}")
                    continue
                
                filename = os.path.basename(file_path)
                # 如果文件名已存在，添加序号避免冲突
                counter = 1
                original_filename = filename
                while filename in pending_files:
                    name, ext = os.path.splitext(original_filename)
                    filename = f"{name}_{counter}{ext}"
                    counter += 1
                    
                pending_files[filename] = file_path
                success_count += 1
                print(f"已添加文件到发送列表: {filename} -> {file_path}")
            
            if success_count > 0:
                message = f"已成功发送 {success_count} 个文件"
                if success_count < len(file_paths):
                    message += f"（共{len(file_paths)}个文件）"
            else:
                message = "发送文件失败"
                
            QTimer.singleShot(0, lambda: self.show_simple_message(message))
            
        except Exception as e:
            print(f"发送文件时出错: {e}")
            QTimer.singleShot(0, lambda: self.show_simple_message(f"发送失败: {str(e)}"))
        finally:
            QTimer.singleShot(0, self.finish_send_with_checkmark)
                                
    def finish_send_with_checkmark(self):
        # 启用按钮并提示
        QTimer.singleShot(0, lambda: self.select_file_button.setEnabled(True))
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
    
    
    def check_connection_status(self):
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
