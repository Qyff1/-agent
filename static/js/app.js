// ============================================================
        // 配置 & 全局状态
        // ============================================================
        var API_BASE = '/api';
        var sessionId = null;
        var attachedFiles = [];  // 待上传的文件列表
        var currentStreamAbort = null;  // 当前流式请求的 AbortController
        var workflowDefinition = null;
        var workflowNodeStates = {};
        var workflowEdgeStates = {};
        var workflowRuntime = {};
        var selectedWorkflowNode = 'router';

        // 使用浏览器原生 fetch，避免控制面板依赖外部 CDN。
        var httpClient = {
            get: function(url) {
                return requestJson(url, { method: 'GET' });
            },
            post: function(url, data) {
                var isFormData = data instanceof FormData;
                var options = {
                    method: 'POST',
                    body: isFormData ? data : JSON.stringify(data || {})
                };
                if (!isFormData) {
                    options.headers = { 'Content-Type': 'application/json' };
                }
                return requestJson(url, options);
            }
        };

        async function requestJson(url, options) {
            var response = await fetch(url, options);
            var data;
            try {
                data = await response.json();
            } catch (e) {
                data = { error: '服务返回了非 JSON 响应' };
            }
            if (!response.ok) {
                var error = new Error(data.error || ('请求失败: HTTP ' + response.status));
                error.response = { status: response.status, data: data };
                throw error;
            }
            return { data: data, status: response.status };
        }

        // ============================================================
        // 真实工作流画布
        // ============================================================
        async function loadWorkflowGraph() {
            try {
                var resp = await httpClient.get(API_BASE + '/workflow_graph');
                workflowDefinition = resp.data;
                renderWorkflowGraph();
                resetWorkflowGraph(false);
            } catch (error) {
                document.getElementById('workflowSummary').textContent = '流程图加载失败：' + error.message;
            }
        }

        function renderWorkflowGraph() {
            if (!workflowDefinition) return;
            var canvas = document.getElementById('workflowCanvas');
            var nodeLayer = document.getElementById('workflowNodes');
            var size = workflowDefinition.canvas || { width: 900, height: 800 };
            canvas.style.width = size.width + 'px';
            canvas.style.height = size.height + 'px';
            nodeLayer.innerHTML = '';

            (workflowDefinition.nodes || []).forEach(function(node) {
                var button = document.createElement('button');
                button.type = 'button';
                button.className = 'workflow-node-card pending';
                button.dataset.nodeId = node.id;
                button.style.left = node.x + 'px';
                button.style.top = node.y + 'px';
                button.setAttribute('aria-label', node.label + '：' + node.description);

                var dot = document.createElement('span');
                dot.className = 'workflow-node-status';
                dot.setAttribute('aria-hidden', 'true');

                var content = document.createElement('span');
                content.className = 'workflow-node-content';

                var kind = document.createElement('span');
                kind.className = 'workflow-node-kind';
                var kindText = document.createElement('span');
                kindText.textContent = node.kind;
                var elapsed = document.createElement('span');
                elapsed.className = 'workflow-node-elapsed';
                elapsed.textContent = '等待';
                kind.appendChild(kindText);
                kind.appendChild(elapsed);

                var label = document.createElement('strong');
                label.className = 'workflow-node-label';
                label.textContent = node.label;

                var description = document.createElement('span');
                description.className = 'workflow-node-description';
                description.textContent = node.description;

                content.appendChild(kind);
                content.appendChild(label);
                content.appendChild(description);
                button.appendChild(dot);
                button.appendChild(content);
                button.addEventListener('click', function() {
                    selectWorkflowNode(node.id);
                });
                nodeLayer.appendChild(button);
            });

            requestAnimationFrame(drawWorkflowEdges);
        }

        function resetWorkflowGraph(updateSummary) {
            if (!workflowDefinition) return;
            workflowNodeStates = {};
            workflowEdgeStates = {};
            workflowRuntime = {};
            (workflowDefinition.nodes || []).forEach(function(node) {
                workflowNodeStates[node.id] = 'pending';
            });
            (workflowDefinition.edges || []).forEach(function(edge) {
                workflowEdgeStates[edge.id] = 'pending';
            });
            if (updateSummary !== false) {
                document.getElementById('workflowSummary').textContent = '请求已发送，等待路由';
            }
            updateWorkflowNodes();
            drawWorkflowEdges();
            selectWorkflowNode('router');
        }

        function applyWorkflowEvent(data) {
            if (!workflowDefinition) return;
            if (data.reset) resetWorkflowGraph(false);

            if (data.node && data.status) {
                workflowNodeStates[data.node] = data.status;
                workflowRuntime[data.node] = {
                    text: data.text || '',
                    elapsed_ms: data.elapsed_ms
                };
            }

            (data.activate_nodes || []).forEach(function(nodeId) {
                if (workflowNodeStates[nodeId] !== 'completed') workflowNodeStates[nodeId] = 'active';
            });
            (data.skip_nodes || []).forEach(function(nodeId) {
                if (workflowNodeStates[nodeId] === 'pending') workflowNodeStates[nodeId] = 'skipped';
                (workflowDefinition.edges || []).forEach(function(edge) {
                    if (edge.target === nodeId && workflowEdgeStates[edge.id] === 'pending') {
                        workflowEdgeStates[edge.id] = 'skipped';
                    }
                });
            });
            (data.active_edges || []).forEach(function(edgeId) {
                if (workflowEdgeStates[edgeId] !== 'completed') workflowEdgeStates[edgeId] = 'active';
            });
            (data.complete_edges || []).forEach(function(edgeId) {
                workflowEdgeStates[edgeId] = 'completed';
            });

            var panel = document.getElementById('workflowPanel');
            panel.classList.remove('collapsed');
            document.getElementById('workflowToggle').textContent = '收起';
            updateWorkflowNodes();
            drawWorkflowEdges();
            updateWorkflowSummary(data.text || '流程状态已更新');

            var focusNode = (data.activate_nodes || [])[0] || data.node;
            if (focusNode) {
                selectWorkflowNode(focusNode);
                scrollWorkflowNodeIntoView(focusNode);
            }
        }

        function updateWorkflowNodes() {
            if (!workflowDefinition) return;
            (workflowDefinition.nodes || []).forEach(function(node) {
                var card = document.querySelector('.workflow-node-card[data-node-id="' + node.id + '"]');
                if (!card) return;
                var state = workflowNodeStates[node.id] || 'pending';
                card.className = 'workflow-node-card ' + state + (selectedWorkflowNode === node.id ? ' selected' : '');
                var elapsed = card.querySelector('.workflow-node-elapsed');
                var runtime = workflowRuntime[node.id] || {};
                elapsed.textContent = formatWorkflowElapsed(runtime.elapsed_ms, state);
            });
        }

        function formatWorkflowElapsed(value, state) {
            if (state === 'active') return '运行中';
            if (state === 'skipped') return '未走此分支';
            if (state === 'failed') return value == null ? '需修复' : formatDuration(value);
            if (state !== 'completed') return '等待';
            return value == null ? '完成' : formatDuration(value);
        }

        function formatDuration(milliseconds) {
            if (milliseconds < 1000) return milliseconds + 'ms';
            return (milliseconds / 1000).toFixed(milliseconds < 10000 ? 1 : 0) + 's';
        }

        function updateWorkflowSummary(latestText) {
            if (!workflowDefinition) return;
            var completed = 0;
            var activeLabels = [];
            (workflowDefinition.nodes || []).forEach(function(node) {
                if (workflowNodeStates[node.id] === 'completed') completed += 1;
                if (workflowNodeStates[node.id] === 'active') activeLabels.push(node.label);
            });
            var summary = activeLabels.length > 0
                ? '运行中：' + activeLabels.join('、')
                : (latestText || '等待任务开始');
            document.getElementById('workflowSummary').textContent = summary + ' · 已完成 ' + completed + ' 个节点';
        }

        function selectWorkflowNode(nodeId) {
            if (!workflowDefinition) return;
            var node = (workflowDefinition.nodes || []).find(function(item) { return item.id === nodeId; });
            if (!node) return;
            selectedWorkflowNode = nodeId;
            updateWorkflowNodes();
            var runtime = workflowRuntime[nodeId];
            var detail = document.getElementById('workflowDetail');
            detail.innerHTML = '';

            var kind = document.createElement('span');
            kind.className = 'workflow-detail-kind';
            kind.textContent = node.kind;
            var label = document.createElement('strong');
            label.textContent = node.label;
            var description = document.createElement('span');
            description.textContent = runtime && runtime.text
                ? runtime.text
                : node.description;
            detail.appendChild(kind);
            detail.appendChild(label);
            detail.appendChild(description);
        }

        function scrollWorkflowNodeIntoView(nodeId) {
            var node = workflowDefinition && (workflowDefinition.nodes || []).find(function(item) { return item.id === nodeId; });
            var viewport = document.getElementById('workflowViewport');
            if (!node || !viewport) return;
            viewport.scrollTo({
                left: Math.max(0, node.x - viewport.clientWidth / 2),
                top: Math.max(0, node.y - 72),
                behavior: 'smooth'
            });
        }

        function toggleWorkflowPanel() {
            var panel = document.getElementById('workflowPanel');
            var collapsed = panel.classList.toggle('collapsed');
            document.getElementById('workflowToggle').textContent = collapsed ? '显示流程' : '收起';
            if (!collapsed) requestAnimationFrame(drawWorkflowEdges);
        }

        function toggleWorkflowExpand() {
            var panel = document.getElementById('workflowPanel');
            panel.classList.remove('collapsed');
            var expanded = panel.classList.toggle('expanded');
            document.getElementById('workflowExpand').textContent = expanded ? '退出展开' : '展开画布';
            document.getElementById('workflowToggle').textContent = '收起';
            requestAnimationFrame(drawWorkflowEdges);
        }

        function drawWorkflowEdges() {
            if (!workflowDefinition) return;
            var canvas = document.getElementById('workflowEdges');
            var size = workflowDefinition.canvas || { width: 900, height: 800 };
            var ratio = window.devicePixelRatio || 1;
            canvas.width = size.width * ratio;
            canvas.height = size.height * ratio;
            canvas.style.width = size.width + 'px';
            canvas.style.height = size.height + 'px';
            var context = canvas.getContext('2d');
            context.scale(ratio, ratio);
            context.clearRect(0, 0, size.width, size.height);

            (workflowDefinition.edges || []).forEach(function(edge) {
                drawWorkflowEdge(context, edge);
            });
        }

        function drawWorkflowEdge(context, edge) {
            var source = workflowDefinition.nodes.find(function(node) { return node.id === edge.source; });
            var target = workflowDefinition.nodes.find(function(node) { return node.id === edge.target; });
            if (!source || !target) return;

            var nodeWidth = 230;
            var nodeHeight = 78;
            var start = { x: source.x, y: source.y + nodeHeight };
            var end = { x: target.x, y: target.y };
            var controlOne = { x: start.x, y: start.y + Math.max(26, (end.y - start.y) * 0.45) };
            var controlTwo = { x: end.x, y: end.y - Math.max(26, (end.y - start.y) * 0.45) };

            if (Math.abs(source.y - target.y) < 10) {
                var direction = target.x > source.x ? 1 : -1;
                start = { x: source.x + direction * nodeWidth / 2, y: source.y + nodeHeight / 2 };
                end = { x: target.x - direction * nodeWidth / 2, y: target.y + nodeHeight / 2 };
                var arc = edge.id === 'repair-review' ? 72 : -72;
                controlOne = { x: start.x + direction * 90, y: start.y + arc };
                controlTwo = { x: end.x - direction * 90, y: end.y + arc };
            } else if (end.y < start.y) {
                start = { x: source.x - nodeWidth / 2, y: source.y + nodeHeight / 2 };
                end = { x: target.x + nodeWidth / 2, y: target.y + nodeHeight / 2 };
                controlOne = { x: start.x - 120, y: start.y };
                controlTwo = { x: end.x + 120, y: end.y };
            }

            var state = workflowEdgeStates[edge.id] || 'pending';
            var color = '#315077';
            if (state === 'active') color = '#64ffda';
            if (state === 'completed') color = '#2cc7a1';
            if (state === 'skipped') color = '#263552';
            context.save();
            context.strokeStyle = color;
            context.lineWidth = state === 'active' ? 2.4 : 1.5;
            context.setLineDash(state === 'pending' || state === 'skipped' ? [5, 5] : []);
            context.beginPath();
            context.moveTo(start.x, start.y);
            context.bezierCurveTo(controlOne.x, controlOne.y, controlTwo.x, controlTwo.y, end.x, end.y);
            context.stroke();
            drawWorkflowArrow(context, end, controlTwo, color);
            drawWorkflowEdgeLabel(context, edge.label, start, controlOne, controlTwo, end, color);
            context.restore();
        }

        function drawWorkflowArrow(context, end, control, color) {
            var angle = Math.atan2(end.y - control.y, end.x - control.x);
            var length = 7;
            context.fillStyle = color;
            context.beginPath();
            context.moveTo(end.x, end.y);
            context.lineTo(end.x - length * Math.cos(angle - Math.PI / 6), end.y - length * Math.sin(angle - Math.PI / 6));
            context.lineTo(end.x - length * Math.cos(angle + Math.PI / 6), end.y - length * Math.sin(angle + Math.PI / 6));
            context.closePath();
            context.fill();
        }

        function drawWorkflowEdgeLabel(context, label, start, controlOne, controlTwo, end, color) {
            var x = cubicPoint(start.x, controlOne.x, controlTwo.x, end.x, 0.5);
            var y = cubicPoint(start.y, controlOne.y, controlTwo.y, end.y, 0.5);
            context.font = '10px Segoe UI, Microsoft YaHei, sans-serif';
            var width = context.measureText(label).width + 10;
            context.fillStyle = '#1a1a2e';
            context.fillRect(x - width / 2, y - 8, width, 15);
            context.fillStyle = color;
            context.textAlign = 'center';
            context.textBaseline = 'middle';
            context.fillText(label, x, y);
        }

        function cubicPoint(start, controlOne, controlTwo, end, t) {
            var inverse = 1 - t;
            return inverse * inverse * inverse * start
                + 3 * inverse * inverse * t * controlOne
                + 3 * inverse * t * t * controlTwo
                + t * t * t * end;
        }

        function markWorkflowRunFailed(message) {
            if (!workflowDefinition) return;
            var activeNode = Object.keys(workflowNodeStates).find(function(nodeId) {
                return workflowNodeStates[nodeId] === 'active';
            });
            if (activeNode) {
                workflowNodeStates[activeNode] = 'failed';
                workflowRuntime[activeNode] = { text: message || '执行失败' };
                updateWorkflowNodes();
                selectWorkflowNode(activeNode);
                updateWorkflowSummary(message || '执行失败');
            }
        }

        window.addEventListener('resize', function() {
            requestAnimationFrame(drawWorkflowEdges);
        });

        // ============================================================
        // 侧边栏选项卡切换
        // ============================================================
        document.querySelectorAll('.sidebar-tab').forEach(function(tab) {
            tab.addEventListener('click', function() {
                // 切换选项卡激活状态
                document.querySelectorAll('.sidebar-tab').forEach(function(t) { t.classList.remove('active'); });
                this.classList.add('active');
                // 切换面板显示
                document.querySelectorAll('.sidebar-panel').forEach(function(p) { p.classList.remove('active'); });
                document.getElementById(this.dataset.panel).classList.add('active');
            });
        });

        // ============================================================
        // 会话管理
        // ============================================================
        async function createSession() {
            try {
                var resp = await httpClient.post(API_BASE + '/create_session');
                sessionId = resp.data.session_id;
                console.log('会话已创建:', sessionId);
            } catch (e) {
                console.error('创建会话失败:', e);
                sessionId = 'local_' + Date.now();
            }
        }

        async function clearSession() {
            // 先提示保存
            var messagesDiv = document.getElementById('messages');
            var msgElements = messagesDiv.querySelectorAll('.message');
            if (msgElements.length > 0) {
                var doSave = confirm('是否将当前对话保存到 memory.md 后再清空？\n\n点击"确定"保存并清空，"取消"仅清空不保存。');
                if (doSave) {
                    await doSaveConversation();
                }
            }

            // 清空消息区
            messagesDiv.innerHTML = '<div class="welcome-message" id="welcome">' +
                '<div class="welcome-icon">🗑</div>' +
                '<div class="welcome-text">会话已清空，有什么需要帮助的吗？</div>' +
                '</div>';
            resetWorkflowGraph();

            if (sessionId) {
                try {
                    await httpClient.post(API_BASE + '/clear_session', { session_id: sessionId });
                } catch (e) {
                    console.error('清空会话失败:', e);
                }
            }
        }

        /** 收集当前对话中的所有消息 */
        function collectMessages() {
            var messages = [];
            var messagesDiv = document.getElementById('messages');
            var msgElements = messagesDiv.querySelectorAll('.message');
            msgElements.forEach(function(el) {
                var role = el.classList.contains('user') ? 'user' : 'assistant';
                var contentDiv = el.querySelector('.message-content');
                if (contentDiv) {
                    var text = contentDiv.textContent || contentDiv.innerText || '';
                    if (text.trim()) {
                        messages.push({ role: role, content: text.trim() });
                    }
                }
            });
            return messages;
        }

        /** 执行对话保存 */
        async function doSaveConversation() {
            var messages = collectMessages();
            if (messages.length === 0) return false;

            try {
                var resp = await httpClient.post(API_BASE + '/save_conversation', {
                    session_id: sessionId,
                    messages: messages,
                    manual: true
                });
                if (resp.data.success) {
                    console.log('[Memory] 对话已保存');
                    return true;
                }
            } catch (e) {
                console.error('[Memory] 保存失败:', e);
            }
            return false;
        }

        /** 保存对话按钮点击 */
        async function saveConversation() {
            var messages = collectMessages();
            if (messages.length === 0) {
                alert('当前对话为空，无需保存');
                return;
            }
            var ok = await doSaveConversation();
            if (ok) {
                // 临时显示保存成功提示
                showToolStatus('💾 对话已保存到 memory.md');
                setTimeout(hideToolStatus, 2500);
            } else {
                alert('保存失败，请检查后端服务是否正常运行');
            }
        }

        // ============================================================
        // 文件处理功能
        // ============================================================

        /** 格式化文件大小 */
        function formatFileSize(bytes) {
            if (bytes < 1024) return bytes + ' B';
            if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
            return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
        }

        /** 根据文件扩展名返回图标 */
        function getFileIcon(name) {
            var ext = name.split('.').pop().toLowerCase();
            var iconMap = {
                jpg: '🖼', jpeg: '🖼', png: '🖼', gif: '🖼', webp: '🖼', bmp: '🖼', svg: '🖼',
                docx: '📝', pdf: '📄', xlsx: '📊', pptx: '📽',
                txt: '📃', md: '📃', json: '📋', csv: '📊',
                py: '💻', js: '💻', html: '💻', css: '💻', log: '📃',
                zip: '📦', rar: '📦', '7z': '📦'
            };
            return iconMap[ext] || '📎';
        }

        /** 添加文件到预览区 */
        function addFilePreview(file) {
            attachedFiles.push(file);
            renderFilePreviews();
        }

        /** 移除预览区文件 */
        function removeFilePreview(index) {
            attachedFiles.splice(index, 1);
            renderFilePreviews();
        }

        /** 渲染文件预览区 */
        function renderFilePreviews() {
            var container = document.getElementById('filePreview');
            container.innerHTML = '';

            if (attachedFiles.length === 0) {
                container.classList.remove('has-files');
                return;
            }

            container.classList.add('has-files');
            attachedFiles.forEach(function(file, i) {
                var item = document.createElement('div');
                item.className = 'file-preview-item';
                item.innerHTML =
                    '<span class="file-icon">' + getFileIcon(file.name) + '</span>' +
                    '<div class="file-info">' +
                    '<div class="file-name" title="' + escapeHtml(file.name) + '">' + escapeHtml(file.name) + '</div>' +
                    '<div class="file-size">' + formatFileSize(file.size) + '</div>' +
                    '</div>' +
                    '<button class="file-remove" onclick="removeFilePreview(' + i + ')" title="移除">✕</button>';
                container.appendChild(item);
            });
        }

        /** 清空文件预览 */
        function clearAttachedFiles() {
            attachedFiles = [];
            renderFilePreviews();
        }

        /** 处理文件选择（点击附件按钮） */
        function handleFileSelect(event) {
            var files = event.target.files;
            for (var i = 0; i < files.length; i++) {
                addFilePreview(files[i]);
            }
            event.target.value = '';
        }

        // ============================================================
        // 拖拽上传事件处理
        // ============================================================
        var dropCounter = 0;

        document.addEventListener('dragenter', function(e) {
            e.preventDefault();
            dropCounter++;
            if (dropCounter === 1) {
                document.getElementById('dropOverlay').classList.add('active');
            }
        });

        document.addEventListener('dragleave', function(e) {
            dropCounter--;
            if (dropCounter <= 0) {
                document.getElementById('dropOverlay').classList.remove('active');
                dropCounter = 0;
            }
        });

        document.addEventListener('dragover', function(e) {
            e.preventDefault();
        });

        document.addEventListener('drop', function(e) {
            e.preventDefault();
            dropCounter = 0;
            document.getElementById('dropOverlay').classList.remove('active');

            var files = e.dataTransfer.files;
            for (var i = 0; i < files.length; i++) {
                addFilePreview(files[i]);
            }
        });

        // 粘贴图片支持
        document.addEventListener('paste', function(e) {
            var items = e.clipboardData && e.clipboardData.items;
            if (!items) return;

            for (var i = 0; i < items.length; i++) {
                if (items[i].kind === 'file') {
                    var file = items[i].getAsFile();
                    if (file) addFilePreview(file);
                }
            }
        });

        // 附件按钮点击
        document.getElementById('attachBtn').addEventListener('click', function() {
            document.getElementById('fileInput').click();
        });

        // ============================================================
        // 聊天功能（流式 + 文件上传）
        // ============================================================

        /** 上传文件到服务器，返回文件路径列表 */
        async function uploadAttachedFiles() {
            var paths = [];
            for (var i = 0; i < attachedFiles.length; i++) {
                var file = attachedFiles[i];
                var formData = new FormData();
                formData.append('file', file);

                try {
                    var resp = await httpClient.post(API_BASE + '/upload_file', formData);
                    if (resp.data.success) {
                        paths.push(resp.data.file_path);
                    }
                } catch (e) {
                    var errMsg = e.response && e.response.data && e.response.data.error
                        ? e.response.data.error : '上传失败';
                    console.error('文件上传失败:', file.name, errMsg);
                    addMessage('assistant', '文件上传失败 [' + file.name + ']: ' + errMsg, true);
                }
            }
            clearAttachedFiles();
            return paths;
        }

        async function sendMessage(event) {
            event.preventDefault();
            var input = document.getElementById('messageInput');
            var message = input.value.trim();
            if (!message || !sessionId) return;

            // 如果有附件，先上传
            var filePaths = [];
            if (attachedFiles.length > 0) {
                filePaths = await uploadAttachedFiles();
            }

            // 构建带文件路径的消息
            var fullMessage = message;
            if (filePaths.length > 0) {
                fullMessage = message + '\n[用户上传的文件路径: ' + filePaths.join(', ') + ']';
            }

            // 显示用户消息
            addMessage('user', message);
            input.value = '';
            resetWorkflowGraph();
            setLoading(true);

            // 使用流式请求
            await sendMessageStream(fullMessage);
        }

        /** 流式发送消息并接收 SSE 响应 */
        async function sendMessageStream(message) {
            // 取消之前的流式请求
            if (currentStreamAbort) {
                currentStreamAbort.abort();
            }
            currentStreamAbort = new AbortController();

            var responseDiv = null;   // 回复消息容器
            var responseText = '';    // 累积的回复文本
            var currentTool = null;   // 当前正在执行的工具
            var reportUrl = '';       // 审计报告下载地址

            try {
                var response = await fetch(API_BASE + '/chat/stream', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ session_id: sessionId, message: message }),
                    signal: currentStreamAbort.signal
                });

                if (!response.ok) {
                    var errData = await response.json().catch(function() { return {}; });
                    throw new Error(errData.error || '请求失败 (HTTP ' + response.status + ')');
                }

                var reader = response.body.getReader();
                var decoder = new TextDecoder();
                var buffer = '';

                while (true) {
                    var result = await reader.read();
                    var done = result.done;
                    var value = result.value;

                    if (value) {
                        buffer += decoder.decode(value, { stream: true });
                    }

                    var lines = buffer.split('\n');
                    buffer = lines.pop() || '';

                    for (var i = 0; i < lines.length; i++) {
                        var line = lines[i];
                        if (line.startsWith('data: ')) {
                            try {
                                var data = JSON.parse(line.slice(6));
                                switch (data.type) {
                                    case 'status':
                                        if (data.content === 'workflow_progress') {
                                            applyWorkflowEvent(data);
                                            showToolStatus(data.text || '流程状态已更新');
                                        } else if (data.content === 'thinking') {
                                            showToolStatus('正在理解您的请求...');
                                        } else if (data.content === 'tool_call') {
                                            currentTool = true;
                                            showToolStatus('正在处理当前步骤...');
                                        } else if (data.content === 'tool_done') {
                                            currentTool = null;
                                            showToolStatus('当前步骤已完成，正在继续审查...');
                                        } else if (data.content === 'skill_triggered') {
                                            showToolStatus('已触发技能: ' + (data.skill || ''));
                                            setTimeout(hideToolStatus, 2000);
                                        } else if (data.text) {
                                            showToolStatus(data.text);
                                        }
                                        break;

                                    case 'response':
                                        if (!responseDiv) {
                                            removeLoading();
                                            responseDiv = createAssistantMessageDiv();
                                        }
                                        hideToolStatus();
                                        responseText += data.content;
                                        if (data.report_url) reportUrl = data.report_url;
                                        responseDiv.querySelector('.message-content').innerHTML = renderMarkdown(responseText);
                                        scrollToBottom();
                                        break;

                                    case 'error':
                                        removeLoading();
                                        hideToolStatus();
                                        markWorkflowRunFailed(data.content);
                                        addMessage('assistant', '错误: ' + data.content, true);
                                        break;

                                    case 'done':
                                        if (reportUrl && responseText.indexOf(reportUrl) === -1) {
                                            responseText += '\n\n[⬇ 下载 Markdown 审计报告](' + reportUrl + ')';
                                        }
                                        if (!responseDiv && responseText) {
                                            removeLoading();
                                            responseDiv = createAssistantMessageDiv();
                                        }
                                        if (responseDiv) {
                                            responseDiv.querySelector('.message-content').innerHTML = renderMarkdown(responseText);
                                        }
                                        hideToolStatus();
                                        break;
                                }
                            } catch (parseErr) {
                                // 跳过解析失败的行
                            }
                        }
                    }

                    if (done) break;
                }
            } catch (e) {
                if (e.name === 'AbortError') {
                    console.log('流式请求已取消');
                    return;
                }
                removeLoading();
                hideToolStatus();
                var errMsg = e.message || '抱歉，发生了未知错误';
                markWorkflowRunFailed(errMsg);
                addMessage('assistant', errMsg, true);
            }

            setLoading(false);
            currentStreamAbort = null;
        }

        /** 创建 assistant 消息容器，返回 DOM 元素 */
        function createAssistantMessageDiv() {
            var messagesDiv = document.getElementById('messages');
            var msgDiv = document.createElement('div');
            msgDiv.className = 'message assistant';
            msgDiv.id = 'streaming-response';

            var contentDiv = document.createElement('div');
            contentDiv.className = 'message-content';
            contentDiv.innerHTML = '';

            msgDiv.appendChild(contentDiv);
            messagesDiv.appendChild(msgDiv);
            return msgDiv;
        }

        /** 显示工具状态栏 */
        function showToolStatus(text) {
            var bar = document.getElementById('toolStatus');
            var textEl = document.getElementById('toolStatusText');
            textEl.textContent = text;
            bar.classList.add('visible');
        }

        /** 隐藏工具状态栏 */
        function hideToolStatus() {
            var bar = document.getElementById('toolStatus');
            bar.classList.remove('visible');
        }

        /**
         * 在消息区域添加一条消息
         * @param {string} role  - 'user' | 'assistant'
         * @param {string} content - 消息内容
         * @param {boolean} isError - 是否为错误消息
         */
        function addMessage(role, content, isError) {
            var messagesDiv = document.getElementById('messages');
            var welcome = document.getElementById('welcome');
            if (welcome) welcome.remove();

            var msgDiv = document.createElement('div');
            msgDiv.className = 'message ' + role;

            var contentDiv = document.createElement('div');
            contentDiv.className = 'message-content' + (isError ? ' error' : '');

            // 用户消息直接显示原文，AI 消息使用 Markdown 渲染
            if (role === 'assistant' && !isError) {
                contentDiv.innerHTML = renderMarkdown(content);
            } else {
                contentDiv.textContent = content;
            }

            msgDiv.appendChild(contentDiv);
            messagesDiv.appendChild(msgDiv);
            messagesDiv.scrollTop = messagesDiv.scrollHeight;
        }

        /** 滚动到底部 */
        function scrollToBottom() {
            var messagesDiv = document.getElementById('messages');
            messagesDiv.scrollTop = messagesDiv.scrollHeight;
        }

        /** 切换输入区域加载状态 */
        function setLoading(loading) {
            var btn = document.getElementById('sendBtn');
            var input = document.getElementById('messageInput');
            btn.disabled = loading;
            input.disabled = loading;

            if (loading) {
                removeLoading();
                var messagesDiv = document.getElementById('messages');
                var loadDiv = document.createElement('div');
                loadDiv.className = 'message assistant';
                loadDiv.id = 'loading-msg';
                loadDiv.innerHTML = '<div class="message-content"><div class="loading-dots"><span></span><span></span><span></span></div></div>';
                messagesDiv.appendChild(loadDiv);
                messagesDiv.scrollTop = messagesDiv.scrollHeight;
            } else {
                removeLoading();
                // 移除流式响应的 id 标记（使其成为普通消息）
                var streamDiv = document.getElementById('streaming-response');
                if (streamDiv) streamDiv.removeAttribute('id');
            }
        }

        /** 移除加载动画 */
        function removeLoading() {
            var el = document.getElementById('loading-msg');
            if (el) el.remove();
        }

        // Enter 发送
        document.getElementById('messageInput').addEventListener('keydown', function(e) {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                sendMessage(e);
            }
        });

        // ============================================================
        // 侧边栏数据加载
        // ============================================================

        /** 加载审查能力列表 */
        async function loadTools() {
            var container = document.getElementById('tools-list');
            try {
                var resp = await httpClient.get(API_BASE + '/tools');
                var tools = resp.data.tools || [];

                if (tools.length === 0) {
                    container.innerHTML = '<div class="empty-state">' +
                        '<div class="icon">🔍</div>' +
                        '<div class="text">审查能力状态暂不可用</div>' +
                        '</div>';
                    return;
                }

                var html = '';
                tools.forEach(function(t) {
                    var badgeClass = t.enabled ? 'enabled' : 'disabled';
                    var badgeText = t.enabled ? '已就绪' : '未就绪';
                    html += '<div class="panel-card">' +
                        '<div class="card-name">' + escapeHtml(t.display_name) +
                        ' <span class="status-badge ' + badgeClass + '">' + badgeText + '</span></div>' +
                        '<div class="card-desc">' + escapeHtml(t.description) + '</div>' +
                        '</div>';
                });
                container.innerHTML = html;
            } catch (e) {
                container.innerHTML = '<div class="empty-state"><div class="text">加载失败: ' + escapeHtml(e.message) + '</div></div>';
            }
        }

        /** 加载外部数据服务状态 */
        async function loadMcpServices() {
            var container = document.getElementById('mcp-list');
            try {
                var resp = await httpClient.get(API_BASE + '/mcp_services');
                var services = resp.data.mcp_services || [];

                if (services.length === 0) {
                    container.innerHTML =
                        '<div class="placeholder-hint">' +
                        '<p>数据服务状态暂不可用</p>' +
                        '</div>';
                    return;
                }

                var html = '';
                services.forEach(function(s) {
                    var badgeClass = s.enabled ? 'enabled' : 'disabled';
                    var badgeText = s.enabled ? '已启用' : '已禁用';
                    html += '<div class="panel-card">' +
                        '<div class="card-name">' + escapeHtml(s.display_name || s.name) +
                        ' <span class="status-badge ' + badgeClass + '">' + badgeText + '</span></div>' +
                        '<div class="card-desc">' + escapeHtml(s.description || '无描述') + '</div>' +
                        '</div>';
                });
                container.innerHTML = html;
            } catch (e) {
                container.innerHTML = '<div class="empty-state"><div class="text">加载失败: ' + escapeHtml(e.message) + '</div></div>';
            }
        }

        /** 加载审查流程列表 */
        async function loadSkills() {
            var container = document.getElementById('skills-list');
            try {
                var resp = await httpClient.get(API_BASE + '/skills');
                var skills = resp.data.skills || [];

                if (skills.length === 0) {
                    container.innerHTML =
                        '<div class="placeholder-hint">' +
                        '<p>审查流程状态暂不可用</p>' +
                        '</div>';
                    return;
                }

                var html = '';
                skills.forEach(function(s) {
                    var badgeClass = s.status === 'workflow' ? 'placeholder' :
                        (s.status === 'enabled' ? 'enabled' : 'disabled');
                    var badgeText = s.status_text || '状态未知';
                    html += '<div class="panel-card">' +
                        '<div class="card-name">' + escapeHtml(s.display_name || s.name) +
                        ' <span class="status-badge ' + badgeClass + '">' + badgeText + '</span></div>' +
                        '<div class="card-desc">' + escapeHtml(s.description || '无描述') + '</div>' +
                        '</div>';
                });
                container.innerHTML = html;
            } catch (e) {
                container.innerHTML = '<div class="empty-state"><div class="text">加载失败: ' + escapeHtml(e.message) + '</div></div>';
            }
        }

        /** 加载知识库条目 */
        async function loadKnowledge() {
            var container = document.getElementById('knowledge-list');
            try {
                var resp = await httpClient.get(API_BASE + '/knowledge');
                var entries = resp.data.entries || [];
                var rag = resp.data.rag || {};

                // RAG 状态栏
                var ragStatusHtml = '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;padding:8px 12px;background:rgba(100,255,218,0.05);border-radius:6px;font-size:0.8rem;">' +
                    '<span>🔍 RAG: <span style="color:' + (rag.total_indexed > 0 ? '#64ffda' : '#ffc107') + ';">' +
                    (rag.total_indexed > 0 ? '已索引 ' + rag.total_indexed + ' 条' : rag.status || '未初始化') +
                    '</span></span>' +
                    '<button onclick="reindexKnowledge(event)" style="padding:3px 8px;font-size:0.7rem;background:transparent;border:1px solid #0f3460;color:#8892b0;border-radius:4px;cursor:pointer;" title="重建向量索引">🔄 重建索引</button>' +
                    '</div>';

                if (entries.length === 0) {
                    container.innerHTML = ragStatusHtml +
                        '<div class="placeholder-hint">' +
                        '<p>📚 知识库为空</p>' +
                        '<p style="margin-top:8px;">请在 <code>knowledge.md</code> 中添加知识条目</p>' +
                        '<p style="margin-top:4px;font-size:0.8rem;">格式参见文件中的示例</p>' +
                        '</div>' +
                        '<div style="margin-top:12px;">' + renderKnowledgeExample() + '</div>';
                    return;
                }

                // 按分类分组
                var categories = {};
                entries.forEach(function(e) {
                    if (!categories[e.category]) categories[e.category] = [];
                    categories[e.category].push(e);
                });

                var html = ragStatusHtml;
                Object.keys(categories).forEach(function(cat) {
                    html += '<div style="color:#64ffda;font-size:0.8rem;font-weight:600;margin:10px 0 6px 0;">📁 ' + escapeHtml(cat) + '</div>';
                    entries.filter(function(e) { return e.category === cat; }).forEach(function(e) {
                        var tagsHtml = (e.tags || '').split(',').map(function(t) {
                            return '<span style="display:inline-block;background:rgba(100,255,218,0.1);color:#64ffda;padding:1px 6px;border-radius:8px;font-size:0.7rem;margin:2px;">' + escapeHtml(t.trim()) + '</span>';
                        }).join('');
                        html += '<div class="panel-card">' +
                            '<div class="card-name">' + escapeHtml(e.title) + '</div>' +
                            '<div class="card-desc">' + escapeHtml(e.content.substring(0, 150)) + (e.content.length > 150 ? '...' : '') + '</div>' +
                            '<div class="card-meta">' + tagsHtml + ' | 更新: ' + escapeHtml(e.updated) + '</div>' +
                            '</div>';
                    });
                });
                container.innerHTML = html;
            } catch (e) {
                container.innerHTML = '<div class="empty-state"><div class="text">加载失败: ' + escapeHtml(e.message) + '</div></div>';
            }
        }

        /** 重建 RAG 向量索引 */
        async function reindexKnowledge(clickEvent) {
            var btn = clickEvent.currentTarget;
            btn.disabled = true;
            btn.textContent = '⏳ 索引中...';
            try {
                var resp = await httpClient.post(API_BASE + '/knowledge/reindex');
                if (resp.data.success) {
                    showToolStatus('✅ 索引重建完成: 知识库 ' + resp.data.knowledge_count + ' 条, 记忆 ' + resp.data.memory_count + ' 条');
                    setTimeout(hideToolStatus, 3000);
                    loadKnowledge(); // 刷新面板
                } else {
                    alert('索引重建失败: ' + (resp.data.error || '未知错误'));
                }
            } catch (e) {
                alert('请求失败: ' + (e.message || '网络错误'));
            }
            btn.disabled = false;
            btn.textContent = '🔄 重建索引';
        }

        /** 渲染知识库示例 */
        function renderKnowledgeExample() {
            return '<div class="panel-card" style="opacity:0.6;">' +
                '<div class="card-name">📝 Python 虚拟环境 <span class="status-badge placeholder">示例</span></div>' +
                '<div class="card-desc">使用 python -m venv .venv 创建虚拟环境...</div>' +
                '<div class="card-meta">标签: Python, venv | 更新: 2026-01-15</div>' +
                '</div>';
        }

        /** 加载智能审查服务状态 */
        async function loadModelInfo() {
            var container = document.getElementById('model-info');
            try {
                var resp = await httpClient.get(API_BASE + '/model_info');
                var info = resp.data;

                var ready = info.service_status === 'ready';
                container.innerHTML =
                    '<div class="panel-card">' +
                    '<div class="card-name">' + escapeHtml(info.role_name || '企业外勤审查员工') +
                    ' <span class="status-badge ' + (ready ? 'enabled' : 'disabled') + '">' +
                    (ready ? '运行正常' : '配置待完善') + '</span></div>' +
                    '<div class="card-desc">' + escapeHtml(info.description || '智能审查服务状态暂不可用。') + '</div>' +
                    '</div>';
            } catch (e) {
                container.innerHTML = '<div class="empty-state"><div class="text">加载失败: ' + escapeHtml(e.message) + '</div></div>';
            }
        }

        /** HTML 转义，防止 XSS */
        function escapeHtml(str) {
            if (!str) return '';
            return String(str)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }

        /** 把标准 Markdown 表格块转换为安全 HTML。 */
        function renderMarkdownTables(html) {
            var lines = html.split('\n');
            var output = [];
            var index = 0;

            function isTableRow(line) {
                var trimmed = line.trim();
                return trimmed.startsWith('|') && trimmed.endsWith('|');
            }

            function isSeparator(line) {
                return /^\|(?:\s*:?-{3,}:?\s*\|)+$/.test(line.trim());
            }

            function cells(line) {
                return line.trim().slice(1, -1).split('|').map(function(cell) {
                    return cell.trim();
                });
            }

            while (index < lines.length) {
                if (index + 1 < lines.length && isTableRow(lines[index]) && isSeparator(lines[index + 1])) {
                    var headers = cells(lines[index]);
                    index += 2;
                    var rows = [];
                    while (index < lines.length && isTableRow(lines[index])) {
                        rows.push(cells(lines[index]));
                        index += 1;
                    }
                    var table = '<table><thead><tr>' + headers.map(function(header) {
                        return '<th>' + header + '</th>';
                    }).join('') + '</tr></thead><tbody>';
                    rows.forEach(function(row) {
                        table += '<tr>' + row.map(function(cell) {
                            return '<td>' + cell + '</td>';
                        }).join('') + '</tr>';
                    });
                    output.push(table + '</tbody></table>');
                    continue;
                }
                output.push(lines[index]);
                index += 1;
            }
            return output.join('\n');
        }

        /** 简易 Markdown → HTML 转换（安全子集） */
        function renderMarkdown(text) {
            if (!text) return '';

            // 转义 HTML
            var html = escapeHtml(text);

            // 代码块 (```...```)
            html = html.replace(/```(\w*)\n([\s\S]*?)```/g, function(m, lang, code) {
                return '<pre><code>' + code + '</code></pre>';
            });

            // 标准表格
            html = renderMarkdownTables(html);

            // 行内代码 (`...`)
            html = html.replace(/`([^`]+)`/g, '<code>$1</code>');

            // 只允许本站生成的报告下载链接
            html = html.replace(
                /\[([^\]]+)\]\((\/api\/reports\/[A-Za-z0-9._~%\/-]+\.md)\)/g,
                '<a href="$2" download>$1</a>'
            );

            // 标题
            html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
            html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>');
            html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>');

            // 水平线
            html = html.replace(/^---$/gm, '<hr>');

            // 引用
            html = html.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>');

            // 无序列表项
            html = html.replace(/^[\-\*] (.+)$/gm, '<li>$1</li>');

            // 将连续的 <li> 包裹在 <ul> 中
            html = html.replace(/(<li>.*?<\/li>)(?:\s*<br>\s*)?/g, function(m) {
                return m;
            });
            // 合并连续的 <li>（处理 <br> 分隔的情况）
            html = html.replace(/(?:<li>.*?<\/li>(?:<br>)?)+/g, function(m) {
                // 移除尾随 <br>
                var inner = m.replace(/<br>$/, '');
                return '<ul>' + inner + '</ul>';
            });

            // 粗体和斜体
            html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
            html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');

            // 段落：双换行分段
            html = html.replace(/\n\n/g, '</p><p>');
            html = html.replace(/\n/g, '<br>');

            // 包裹段落
            if (html.indexOf('<p>') !== 0 && html.indexOf('<h') !== 0 && html.indexOf('<ul>') !== 0 &&
                html.indexOf('<pre>') !== 0 && html.indexOf('<blockquote>') !== 0 && html.indexOf('<hr>') !== 0) {
                html = '<p>' + html + '</p>';
            }

            return html;
        }

        // ============================================================
        // 初始化
        // ============================================================
        async function init() {
            await createSession();
            await loadWorkflowGraph();
            loadTools();
            loadMcpServices();
            loadSkills();
            loadKnowledge();
            loadModelInfo();
        }

        init();

        // ============================================================
        // 外勤核验快捷操作
        // ============================================================

        /** 一键外勤核验快捷入口 */
        function quickAudit() {
            var filePreview = document.getElementById('filePreview');
            var hasFiles = filePreview && filePreview.children.length > 0;

            var input = document.getElementById('messageInput');
            if (hasFiles) {
                input.value = '审核这份外勤报告，执行全流程核验并生成审计报告';
            } else {
                input.value = '请先上传外勤报告文件（Word、Excel、PDF 或图片），然后我来审核';
            }
            input.focus();

            // 如果有文件，自动发送
            if (hasFiles && input.value) {
                sendMessage(new Event('submit'));
            }
        }
