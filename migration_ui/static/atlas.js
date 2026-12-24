'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const main = document.querySelector('main');
  const notice = document.querySelector('aside');
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const target = location.origin + location.pathname.replace(/\/v1\/st\/migration\/$/, '');
  const phases = {idle: '尚未开始', reading: '正在读取资料', running: '正在整理并写入',
    done: '本批处理结束', cancelled: '已停止', failed: '处理未完成'};
  const counters = ['stored', 'skipped', 'failed', 'unknown'];
  let token = '', maxBytes = 0, library = false;
  let recommended = {}, drafts = {};
  let capabilities, preview, expires;
  const previewMode = () => !!capabilities && !library;
  const selected = () => Array.from($('sessions').querySelectorAll(':checked'), box => Number(box.value));
  const promptMode = () => library ? 'library' : 'chat';
  let report = null, expected = '', timer, busy = false, stopping = false;
  const running = () => ['reading', 'running'].includes(report?.phase);
  const kind = () => library ? $('source-kind').value : 'file';

  $('address').textContent = target;
  class Problem extends Error {
    constructor(message, rejected = false) {
      super(message);
      this.rejected = rejected;
    }
  }
  function showProblem(error) {
    $('error').textContent = error instanceof Problem ? error.message : '连接中断，请重新查询进度。';
    $('error').hidden = false;
    $('error').scrollIntoView({block: 'center'});
  }
  async function api(action, data) {
    const controller = new AbortController();
    const binary = data instanceof File;
    const timeout = setTimeout(() => controller.abort(), binary ? 930000 : 60000);
    try {
      const response = await fetch('./' + action, {
        method: data ? 'POST' : 'GET', mode: 'same-origin', credentials: 'omit',
        cache: 'no-store', redirect: 'error', signal: controller.signal,
        headers: {Accept: 'application/json', Authorization: 'Bearer ' + token,
          ...(data ? {'Content-Type': binary ? 'application/octet-stream' : 'application/json'} : {})},
        body: binary ? data : data ? JSON.stringify(data) : undefined
      });
      if ([401, 403].includes(response.status)) throw new Problem('请核对 ST 人类令牌和当前网关。', true);
      if ([404, 405].includes(response.status)) throw new Problem('此 ST 尚未提供记忆迁移接口，请核对网关版本。', true);
      if (response.status === 413) {
        const value = await response.json().catch(() => null);
        const detail = typeof value?.error === 'string' && !value.error.includes(token) ? value.error.slice(0, 200) : '';
        throw new Problem(detail || '资料超过代理或服务限制，请拆分后再试。', true);
      }
      if (response.status === 409) throw new Problem('ST 已有其他批次，请断开后重新连接，查看最新进度。');
      const value = await response.json();
      if (!response.ok) {
        const message = typeof value.error === 'string' && !value.error.includes(token)
          ? value.error.slice(0, 200) : '请检查连接和所填信息。';
        throw new Problem(message, [400, 422].includes(response.status));
      }
      return value;
    } finally {
      clearTimeout(timeout);
    }
  }

  function controls() {
    $('human-token').disabled = $('connect').disabled = $('disconnect').disabled = busy;
    $('inputs').disabled = busy || running() || !!expected;
    $('start').disabled = !$('consent').checked || (previewMode() && !selected().length);
    $('read').disabled = !$('source-file').files.length || busy;
    $('refresh').disabled = $('next').disabled = busy;
    $('cancel').disabled = stopping || busy;
  }
  async function action(task) {
    if (busy) return;
    busy = true;
    clearTimeout(timer);
    $('error').hidden = true;
    controls();
    try {
      await task();
      if (running()) timer = setTimeout(refresh, 2000);
    } catch (error) {
      showProblem(error);
    } finally {
      busy = false;
      controls();
    }
  }

  function showStatus(data) {
    if (!Object.hasOwn(phases, data.phase) || (expected && data.request_id !== expected) ||
        (data.phase !== 'idle' && !/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/.test(data.request_id)) ||
        !['total', 'completed', ...counters].every(k => Number.isSafeInteger(data[k]) && data[k] >= 0) ||
        !Array.isArray(data.details)) {
      throw new Problem('未取得本批回执，请刷新进度。断开后重新连接可查看 ST 最近一批。');
    }
    report = data;
    expected = running() ? data.request_id : '';
    $('report').hidden = data.phase === 'idle';
    $('setup').hidden = running();
    $('phase').textContent = stopping && running() ? '正在等待当前请求结束' : phases[data.phase];
    $('bar').max = data.total || 1;
    if (data.phase === 'reading') $('bar').removeAttribute('value');
    else $('bar').value = data.completed;
    $('counts').textContent = data.total ? '已处理 ' + data.completed + ' / ' + data.total + ' 批' : '';
    for (const key of counters) $(key).textContent = data[key];
    $('report-error').textContent = data.error || '';
    $('details').replaceChildren(...data.details.map(item => {
      const row = document.createElement('li');
      row.textContent = '第 ' + item.index + ' 批 · ' + item.code;
      return row;
    }));
    $('resume').textContent = data.unknown ? '请先在 ST 核对结果。待核对的条目已暂停重写。'
      : running() ? '关闭本页后 ST 仍会继续。重新连接可查询进度。停止只影响后续处理。'
      : '重新选择相同资料和整理方式即可继续。已确认写入的记忆将跳过，跳过数也包括来源中被排除的条目。';
    $('cancel').hidden = !running();
    $('next').hidden = running();
  }
  const refresh = () => action(async () => showStatus(await api('status')));
  $('refresh').onclick = refresh;
  $('next').onclick = () => {
    $('report').hidden = true;
    $('setup').scrollIntoView({block: 'start'});
  };
  $('cancel').onclick = () => action(async () => {
    const data = await api('cancel', {request_id: expected});
    stopping = true;
    showStatus(data);
  });

  function dropPreview() {
    clearTimeout(expires);
    if (preview && token) api('discard', {upload_id: preview.upload_id}).catch(() => {});
    preview = null;
    $('picker').hidden = true;
    $('sessions').replaceChildren();
    $('read').textContent = '读取会话';
    $('consent').checked = false;
  }
  function updateSelection() {
    if (!preview) return;
    const count = selected().length;
    $('summary').textContent = preview.source_type + ' · 已选 ' + count + ' / ' + preview.sessions.length;
    $('all').disabled = count === preview.sessions.length;
    $('none').disabled = !count;
    changed();
  }
  $('sessions').onchange = updateSelection;
  for (const actionId of ['all', 'none']) $(actionId).onclick = () => {
    for (const box of $('sessions').querySelectorAll('input')) box.checked = actionId === 'all';
    updateSelection();
  };
  $('read').onclick = () => action(async () => {
    const file = $('source-file').files[0];
    const format = $('source-format').value;
    const limit = format === 'auto' || format === 'zip' ? capabilities?.max_archive_bytes
      : format === 'db' ? capabilities?.max_db_bytes
      : capabilities?.max_archive_bytes && capabilities.max_data_bytes;
    if (!previewMode() || !file?.size || file.size > (limit || capabilities.max_bytes))
      throw new Problem('请选择上传范围内的非空聊天文件。');
    dropPreview();
    $('read').textContent = '正在读取会话…';
    try {
      const result = await api('preview/' + $('source-format').value, file);
      if (!token) return;
      if (!result.upload_id || !Array.isArray(result.sessions) || !result.sessions.length)
        throw new Problem('请重新读取会话。');
      preview = result;
      const single = preview.sessions.length === 1;
      $('sessions').replaceChildren(...preview.sessions.map(session => {
        const row = document.createElement('label');
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.value = session.index;
        box.checked = single;
        const title = document.createElement('span');
        title.textContent = session.title;
        const count = document.createElement('span');
        count.textContent = session.messages + ' 条';
        row.append(box, title, count);
        return row;
      }));
      $('picker').hidden = false;
      expires = setTimeout(() => {
        dropPreview();
        changed();
        $('read').textContent = '预览已过期，重新读取';
      }, capabilities.ttl_seconds * 1000);
      updateSelection();
      $('picker').scrollIntoView({block: 'nearest'});
    } finally {
      $('read').textContent = preview ? '重新读取' : '读取会话';
    }
  });

  function clearCredentials() {
    dropPreview();
    $('source-key').value = $('model-key').value = $('source-file').value = '';
    $('consent').checked = false;
  }
  function disconnect() {
    clearTimeout(timer);
    clearCredentials();
    token = expected = '';
    capabilities = null;
    recommended = {};
    drafts = {};
    report = null;
    stopping = false;
    $('setup').reset();
    $('login').reset();
    $('error').hidden = $('report').hidden = $('disconnect').hidden = $('setup').hidden = true;
    $('login').hidden = false;
    main.classList.remove('wide');
    main.append(notice);
    mode(false);
  }
  $('disconnect').onclick = disconnect;
  window.addEventListener('pagehide', disconnect);
  $('login').onsubmit = event => {
    event.preventDefault();
    action(async () => {
      if (location.protocol !== 'https:' && !['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname))
        throw new Problem('请从 HTTPS 或 ST 本机回环地址打开此页。');
      token = $('human-token').value.trim();
      $('human-token').value = '';
      try {
        if (!/^[!-~]+$/.test(token) || token.startsWith('orb_atlas_'))
          throw new Problem('请填写 ST 部署配置中的人类令牌。');
        const options = await api('options');
        recommended = options.default_prompts ?? {chat: options.default_prompt, library: options.default_prompt};
        maxBytes = options.max_bytes;
        capabilities = options.chat_preview;
        if (![recommended.chat, recommended.library].every(s => typeof s === 'string' && s.trim() && s.length <= 8000) ||
            !Number.isInteger(maxBytes) || maxBytes <= 0 || maxBytes > 4 * 1024 * 1024)
          throw new Problem('请核对 ST 提示词和版本。');
        showStatus(await api('status'));
      } catch (error) {
        token = '';
        throw error;
      }
      drafts = {...recommended};
      $('login').hidden = true;
      $('disconnect').hidden = false;
      main.classList.add('wide');
      document.querySelector('.consent').before(notice);
      mode(false);
    });
  };

  function origin(id) {
    try {
      const url = new URL($(id).value.trim());
      if (url.protocol === 'https:' && !url.username && !url.password && !url.hash &&
          (id === 'source-url' && kind() === 'url' || !url.search)) return url.origin;
    } catch { /* Incomplete input. */ }
    return '';
  }
  function changed() {
    $('consent').checked = false;
    const chat = preview ? preview.source_type + ' · 已选 ' + selected().length + ' 个会话' : '聊天记录';
    const source = kind() === 'file' ? (library ? '旧记忆文件' : chat) : origin('source-url') || '待读取的记忆库';
    $('flow').textContent = source + ' → ' + (origin('model-url') || '外部整理模型') + ' → ' + target;
    controls();
  }
  function hints() {
    const fmt = $('source-format').value;
    const mapped = library && ['file', 'url'].includes(kind()) && ['json', 'jsonl'].includes(fmt);
    $('mapping').hidden = !mapped;
    $('group-tip').textContent = $('group-by').value === 'day'
      ? '使用设备时区 ' + timezone + '。缺少时间的消息归入「日期未注明」。'
      : '由模型按话题分段，写成第一人称记忆。';
    $('format-tip').textContent = previewMode() && !['txt', 'md'].includes(fmt)
      ? capabilities.frontends.join('、') + '。可选 ZIP、DB、JSON、JSONL、TXT 或 Markdown。'
      : fmt === 'zip' ? '使用 Ombre 后台导出的原始备份 ZIP。'
      : mapped ? 'JSON 可用列表或 memories、records 等数组。JSONL 每行一条。'
      : library ? '整份文字作为一条记忆。'
      : ['txt', 'md'].includes(fmt) ? '建议在发言前标明「用户」或「助手」。可在提示词中说明昵称。'
      : '支持含角色和正文的消息列表、会话导出及 ChatGPT 当前分支。';
    changed();
  }
  function sourceChanged() {
    const source = kind(), ob = source.startsWith('ombre');
    $('source-file').value = $('source-url').value = $('source-key').value = '';
    $('text-field').value = 'content';
    dropPreview();
    $('source-format').value = previewMode() ? 'auto' : 'json';
    $('source-file').required = source === 'file';
    $('source-url').required = source !== 'file';
    $('source-key').required = ob;
    $('upload').hidden = source !== 'file';
    $('remote').hidden = source === 'file';
    $('format').hidden = ob;
    $('source-label').textContent = ob ? 'Ombre 后台根地址 · HTTPS' : '完整导出链接 · HTTPS';
    $('key-label').textContent = !ob ? '来源 Bearer 密钥（选填）'
      : source === 'ombre' ? 'ombre_session 会话值' : 'Ombre 后台登录密码';
    $('remote-tip').textContent = ob ? '只读取普通记忆，含归档。跳过自我定义、隐藏记录与锁信。' +
      (source === 'ombre_password' ? '读取结束后退出临时会话。' : '只填会话值。')
      : '填写可直接读取完整导出的公开 HTTPS 地址，凭据请单独填写。';
    hints();
  }
  function mode(isLibrary) {
    library = isLibrary;
    $('prompt-label').textContent = library ? '旧记忆搬迁提示词' : '聊天导入提示词';
    $('model-prompt').value = drafts[promptMode()] ?? '';
    $('prompt-tip').textContent = library
      ? '保留每条原文，补充分类、至少 5 个命中关键词、第一人称短句和摘要。'
      : '按天或事件写成第一人称记忆。可以补充昵称、视角和希望保留的细节。';
    $('mode-chat').setAttribute('aria-pressed', !library);
    $('mode-library').setAttribute('aria-pressed', library);
    $('library').hidden = !library;
    $('chat').hidden = library;
    $('source-kind').value = 'file';
    $('source-file').accept = previewMode() ? '' : '.json,.jsonl,.txt,.md' + (library ? ',.zip' : '');
    $('zip').hidden = $('zip').disabled = !library && !previewMode();
    $('zip').textContent = library ? 'Ombre 备份 ZIP' : '聊天备份 ZIP';
    for (const opt of $('source-format').options)
      if (['auto', 'db'].includes(opt.value)) opt.hidden = opt.disabled = !previewMode();
    $('preview').hidden = !previewMode();
    $('start').textContent = library ? '一键搬迁' : '一键导入';
    $('limit').textContent = previewMode()
      ? capabilities.max_archive_bytes
        ? 'ZIP 上限 ' + capabilities.max_archive_bytes / 1073741824 + ' GiB，数据库 ' +
          (capabilities.max_db_bytes || capabilities.max_bytes) / 1048576 + ' MiB，文本 ' +
          capabilities.max_data_bytes / 1048576 + ' MiB。'
        : '上传最多 ' + capabilities.max_bytes / 1048576 + ' MiB，读取的会话数据最多 ' +
          (capabilities.max_data_bytes || 67108864) / 1048576 + ' MiB。'
      : '单次上限 ' + maxBytes / 1048576 + ' MiB';
    sourceChanged();
  }
  $('mode-chat').onclick = () => { if (library) mode(false); };
  $('mode-library').onclick = () => { if (!library) mode(true); };
  $('group-by').onchange = hints;
  $('source-format').onchange = () => { dropPreview(); hints(); };
  $('source-kind').onchange = sourceChanged;
  $('source-file').onchange = () => {
    dropPreview();
    const ext = $('source-file').files[0]?.name.split('.').pop().toLowerCase();
    if (previewMode())
      $('source-format').value = ext === 'markdown' ? 'md' : ['txt','md','jsonl'].includes(ext) ? ext : 'auto';
    else if (ext && [...$('source-format').options].some(o => o.value === ext && !o.disabled))
      $('source-format').value = ext;
    hints();
  };
  $('source-url').oninput = () => { $('source-key').value = ''; };
  $('model-url').oninput = () => { $('model-key').value = ''; };
  $('setup').oninput = e => e.target === $('consent') ? controls() : changed();
  $('model-prompt').oninput = () => { drafts[promptMode()] = $('model-prompt').value; };
  $('restore').onclick = () => {
    const mode = promptMode();
    drafts[mode] = recommended[mode];
    $('model-prompt').value = drafts[mode];
    changed();
  };

  async function buildRequest() {
    const model = {url: $('model-url').value.trim(), key: $('model-key').value.trim(),
      model: $('model-name').value.trim(), prompt: $('model-prompt').value};
    if (!$('consent').checked || !origin('model-url') || !model.key || !model.model || !model.prompt.trim())
      throw new Problem('请检查模型 HTTPS 地址、模型 ID、API Key、提示词和授权。');
    const source = {kind: kind(), read_consent: true};
    if (previewMode()) {
      if (!preview || !selected().length) throw new Problem('请读取文件并勾选要整理的会话。');
      Object.assign(source, {kind: 'preview', upload_id: preview.upload_id, selected: selected()});
    }
    if (source.kind === 'file' || source.kind === 'url') source.format = $('source-format').value;
    if (!$('mapping').hidden) source.text_field = $('text-field').value.trim() || 'content';
    if (source.kind === 'file') {
      const file = $('source-file').files[0];
      if (!file?.size || file.size > maxBytes) throw new Problem('请选择非空文件，大小不超过 ' + maxBytes / 1024 + ' KB。');
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = '';
      for (let i = 0; i < bytes.length; i += 32768) binary += String.fromCharCode(...bytes.subarray(i, i + 32768));
      source.base64 = btoa(binary);
    } else if (source.kind !== 'preview') {
      if (!origin('source-url')) throw new Problem('请检查来源 HTTPS 地址，凭据单独填写。');
      source.url = $('source-url').value.trim();
      source.key = $('source-key').value;
      if (source.kind !== 'ombre_password') source.key = source.key.trim();
    }
    const keys = [token, model.key, source.key?.trim()].filter(Boolean);
    if (new Set(keys).size !== keys.length) throw new Problem('请为 ST、来源和整理模型分别填写各自的凭据。');
    return {request_id: crypto.randomUUID(), mode: library ? 'library' : 'chat',
      group_by: library ? 'event' : $('group-by').value, timezone, consent: true, source, model};
  }
  $('setup').onsubmit = event => {
    event.preventDefault();
    action(async () => {
      const request = await buildRequest();
      expected = request.request_id;
      stopping = false;
      try {
        showStatus(await api('start', request));
        clearCredentials();
        $('report').scrollIntoView({block: 'start'});
      } catch (error) {
        if (error.rejected) {
          expected = '';
          throw error;
        }
        // Only poll for the same receipt after an ambiguous write. Never repost.
        report = null;
        clearCredentials();
        $('report').hidden = false;
        $('setup').hidden = $('cancel').hidden = $('next').hidden = true;
        $('phase').textContent = '正在核对本批回执';
        $('bar').removeAttribute('value');
        for (const id of [...counters, 'report-error', 'counts', 'details', 'resume']) $(id).textContent = '';
        throw new Problem('开始回执尚未确认，请刷新进度。断开后重新连接可查看 ST 最近一批。');
      }
    });
  };
})();
