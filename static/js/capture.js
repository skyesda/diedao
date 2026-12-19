'use strict';
// 视频解码和摄像头预览留在浏览器。只提交用户启动检测后取得的静态帧。
window.createCaptureInput = function ({ $, fall, mode, request, onResult, setBusy, tell }) {
  const player = $('mediaPreview');
  const supported = (f) => f && (f.type.startsWith('video/') || /\.(mp4|mov|webm|m4v|ogg|ogv|mkv|avi)$/i.test(f.name));
  const camera = () => mode() === 'camera';
  const enabled = () => ['video', 'camera'].includes(mode());
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const localTime = (date) => new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, -1);
  let stream = null,
    file = null,
    url = '',
    generation = 0,
    busy = false,
    opening = false,
    stop = false;
  let disconnected = false;
  const reconnectMessage = '摄像头已断开。请检查设备后点击“重新连接”。';

  function status(text, bad = false) {
    $('uploadStatus').textContent = text;
    $('uploadStatus').className = bad ? 'error' : '';
    if (bad) tell(text, true);
  }
  function ready() {
    return Boolean(
      (camera() ? stream?.active : url && Number.isFinite(player.duration) && player.duration > 0) &&
      player.videoWidth &&
      player.readyState >= 2
    );
  }
  function update() {
    const isCamera = camera(),
      active = ready(),
      locked = busy || opening;
    $('capturePanel').hidden = !enabled();
    if (!enabled()) return;
    $('liveBadge').hidden = !stream;
    $('releaseCamera').hidden = !stream && !opening;
    $('cameraField').hidden = !isCamera;
    $('cameraDevice').disabled = locked || !stream;
    $('captureEmpty').hidden = active || Boolean(url);
    $('captureEmpty').textContent = isCamera
      ? opening
        ? '请在浏览器中允许访问摄像头'
        : disconnected
          ? '摄像头已断开'
          : '摄像头未开启'
      : '选择本地视频后可预览';
    $('fileHelp').textContent = isCamera ? '仅本机使用 · 不录音' : '浏览器本地解码';
    $('fileTitle').textContent = isCamera
      ? stream
        ? '关闭摄像头'
        : opening
          ? '正在请求权限…'
          : '开启摄像头'
      : file?.name || '点击选择或拖入视频';
    $('fileSub').textContent = isCamera
      ? stream
        ? stream.getVideoTracks()[0]?.label
        : '由你决定何时开启和停止'
      : file
        ? (file.size / 1048576).toFixed(1) + ' MB' + (active ? ' · ' + player.duration.toFixed(1) + ' 秒' : '')
        : 'MP4、WebM 等浏览器可播放格式';
    $('browseLabel').textContent = isCamera ? (stream ? '关闭' : '开启') : '浏览';
    $('dropzone').disabled = locked;
    $('captureTitle').textContent = isCamera ? '摄像头预览' : '视频预览';
    $('captureHint').textContent = isCamera
      ? '开启后可拍一张或连续检测。切换模式或离开页面时自动关闭设备。'
      : '从头扫描整段视频，或拖动进度条后只识别当前帧。取帧间隔内的短暂动作可能漏检。';
    $('timeLabel').textContent = isCamera ? '采集时间' : '视频起始时间';
    $('timeRequirement').textContent = isCamera ? '' : '选填';
    $('timeInput').disabled = isCamera || locked;
    $('timeInput').hidden = isCamera;
    $('autoClock').hidden = !isCamera;
    $('locationRequirement').textContent = '选填';
    $('snapshotBtn').textContent = isCamera ? '拍照识别' : '识别当前帧';
    $('snapshotBtn').disabled = locked || !active;
    $('startText').textContent = busy
      ? '正在检测…'
      : isCamera
        ? stream
          ? '连续检测'
          : disconnected
            ? '重新连接'
            : '开启预览'
        : '扫描视频';
    $('startBtn').disabled = locked || (!active && !(isCamera && !stream));
    $('stopCapture').hidden = !busy;
    $('stopCapture').textContent = stop ? '正在停止…' : '停止检测';
    $('stopCapture').disabled = stop;
    $('sampleStep').disabled = locked;
    $('sourceNotice').textContent = '静态帧保存到本机复核队列，每两分钟分段。';
    player.controls = !isCamera && !busy && Boolean(url);
  }
  function release() {
    ++generation;
    opening = false;
    disconnected = false;
    $('cameraDevice').replaceChildren(new Option('默认摄像头', ''));
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null;
    player.pause();
    player.srcObject = null;
    player.removeAttribute('src');
    player.load();
    if (url) URL.revokeObjectURL(url);
    url = '';
    file = null;
  }
  function reset() {
    stop = true;
    release();
    $('capturePanel').hidden = true;
    $('scanMeter').hidden = true;
    $('sampleBox').hidden = true;
    $('timeInput').disabled = false;
    $('timeInput').hidden = false;
    $('autoClock').hidden = true;
    $('timeLabel').textContent = '图片记录时间';
    $('fileHelp').textContent = '本地处理 · 单张≤20MB';
    $('browseLabel').textContent = '浏览';
    $('sourceNotice').textContent = '仅使用公开、AI 生成或经同意拍摄的图片，请勿上传真实监控图。';
  }
  function waitFor(event, token, ms = 12000) {
    return new Promise((resolve, reject) => {
      const done = (error) => {
        clearTimeout(timer);
        player.removeEventListener(event, ok);
        player.removeEventListener('error', bad);
        if (token !== generation || stop) resolve(false);
        else if (error) reject(new Error('无法读取这一帧，请使用浏览器可播放的 MP4 或 WebM 文件。'));
        else resolve(true);
      };
      const ok = () => done(false),
        bad = () => done(true);
      const timer = setTimeout(bad, ms);
      player.addEventListener(event, ok, { once: true });
      player.addEventListener('error', bad, { once: true });
    });
  }
  async function chooseVideo(selected) {
    if (busy || !selected) return;
    if (!supported(selected) || !selected.size) return status('请选择非空的视频文件', true);
    reset();
    stop = false;
    file = selected;
    url = URL.createObjectURL(file);
    const token = generation;
    const loaded = waitFor('loadeddata', token);
    player.src = url;
    player.load();
    status('正在读取视频…');
    update();
    try {
      if (!(await loaded)) return;
      if (player.duration === Infinity) {
        const changed = waitFor('durationchange', token);
        player.currentTime = 1e9;
        if (!(await changed)) return;
        player.currentTime = 0;
      }
      if (!Number.isFinite(player.duration) || !player.videoWidth || player.duration <= 0)
        throw new Error('无法读取视频时长或画面，请更换文件。');
      status('视频已就绪');
    } catch (e) {
      if (token === generation) {
        release();
        status(e.message, true);
      }
    }
    update();
  }
  function closeCamera() {
    stop = true;
    release();
    status('摄像头已关闭');
    update();
  }
  async function openCamera(deviceId) {
    if (!camera() || busy || opening) return;
    if (!navigator.mediaDevices?.getUserMedia)
      return status('当前浏览器无法访问摄像头，请通过本机 localhost、127.0.0.1 或 HTTPS 访问。', true);
    reset();
    stop = false;
    const token = generation;
    opening = true;
    update();
    status('正在请求摄像头权限…');
    try {
      const video = { width: { ideal: 1280 }, height: { ideal: 720 } };
      if (deviceId) video.deviceId = { exact: deviceId };
      const acquired = await navigator.mediaDevices.getUserMedia({ video, audio: false });
      if (generation !== token || !camera()) {
        acquired.getTracks().forEach((t) => t.stop());
        return;
      }
      stream = acquired;
      const track = stream.getVideoTracks()[0];
      track.onended = () => {
        if (generation !== token) return;
        stop = true;
        release();
        disconnected = true;
        update();
        status(reconnectMessage, true);
      };
      player.srcObject = acquired;
      await player.play();
      if (generation !== token) return;
      const devices = await navigator.mediaDevices.enumerateDevices().catch(() => []);
      if (generation !== token) return;
      $('cameraDevice').replaceChildren(
        new Option('默认摄像头', ''),
        ...devices
          .filter((d) => d.kind === 'videoinput')
          .map((d, i) => new Option(d.label || '摄像头 ' + (i + 1), d.deviceId))
      );
      $('cameraDevice').value = track.getSettings().deviceId || '';
      status('预览中 · 尚未开始检测');
    } catch (e) {
      if (generation !== token) return;
      release();
      const reasons = {
        NotAllowedError: '未获得权限，请在浏览器站点设置中允许使用摄像头。',
        NotFoundError: '未找到摄像头，请连接设备后重试。',
        NotReadableError: '摄像头可能正被其他程序占用。',
      };
      status(reasons[e.name] || '无法打开摄像头，请检查设备与浏览器权限。', true);
    } finally {
      if (generation === token) opening = false;
      update();
    }
  }
  function takeFrame() {
    if (!player.videoWidth || player.readyState < 2) throw new Error('画面尚未就绪，请稍后重试。');
    const canvas = document.createElement('canvas');
    const ratio = Math.min(1, 1920 / Math.max(player.videoWidth, player.videoHeight));
    canvas.width = Math.max(1, Math.round(player.videoWidth * ratio));
    canvas.height = Math.max(1, Math.round(player.videoHeight * ratio));
    canvas.getContext('2d', { alpha: false }).drawImage(player, 0, 0, canvas.width, canvas.height);
    return new Promise((resolve, reject) =>
      canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('无法读取当前画面'))), 'image/jpeg', 0.93)
    );
  }
  function fields() {
    const data = new FormData();
    data.append('location', $('locationInput').value.trim());
    data.append('source', $('sourceInput').value);
    data.append('recorded_at', camera() ? '' : $('timeInput').value);
    return data;
  }
  function lock(active) {
    busy = active;
    setBusy(active);
    for (const id of ['locationInput', 'sourceInput', 'clearBtn', 'settingsOpen', 'rulesShortcut'])
      $(id).disabled = active;
    if (!active) $('clearBtn').disabled = !$('recordsBody').children.length;
    update();
  }
  async function snapshot() {
    if (!ready() || busy) return;
    stop = false;
    const token = generation;
    const videoTime = player.currentTime;
    if (!camera()) player.pause();
    const data = fields();
    const start = $('timeInput').value;
    if (camera()) data.set('recorded_at', localTime(new Date()));
    else if (start) data.set('recorded_at', localTime(new Date(new Date(start).getTime() + 1000 * videoTime)));
    data.append('snapshot', mode());
    data.append('offset', String(videoTime));
    lock(true);
    $('stopCapture').hidden = true;
    $('scanMeter').hidden = true;
    status('正在识别当前画面…');
    try {
      data.append('file', await takeFrame(), 'snapshot.jpg');
      if (generation !== token) return;
      const result = await request('/api/upload', { method: 'POST', body: data });
      onResult(result);
      if (generation === token) status('已完成 · 结果见下方复核区');
    } catch (e) {
      if (generation === token) status(e.message, true);
    } finally {
      lock(false);
    }
  }
  function display(result, n, t) {
    const f = result.frame;
    $('sampleBox').hidden = false;
    const preview = $('sampleImg');
    preview.onload = () => {
      const marks = $('sampleMarks');
      const w = preview.naturalWidth,
        h = preview.naturalHeight;
      marks.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
      marks.replaceChildren();
      for (const item of f.detections || []) {
        if (!item.norm) continue;
        const [x, y, r, b] = item.norm;
        const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        for (const [k, v] of Object.entries({ x: x * w, y: y * h, width: (r - x) * w, height: (b - y) * h }))
          rect.setAttribute(k, v);
        marks.append(rect);
      }
    };
    $('sampleMarks').replaceChildren();
    preview.src = f.src;
    const score = f.conf || (fall && f.scene_conf >= 0.9 ? f.scene_conf : 0);
    const type = fall
      ? f.repeat
        ? '重复画面'
        : f.conf
          ? '倒地候选'
          : f.scene_conf >= 0.9
            ? '疑似倒地场景'
            : '未检出倒地候选'
      : f.category;
    $('scanCount').textContent = '已分析 ' + n + ' 帧 · ' + t.toFixed(1) + ' 秒';
    $('sampleDetail').textContent =
      '最近一帧 · ' +
      type +
      (score ? ' ' + Math.round(score * 100) + '%' : '') +
      (fall ? ' · 连续定位 ' + Number(result.duration).toFixed(1) + ' 秒' : '') +
      (result.degraded ? ' · 部分模型不可用' : '');
    $('scanTitle').textContent = result.alarm
      ? fall
        ? '疑似持续倒地 · ' + result.trigger_at
        : '发现疑似刀具，请人工复核'
      : '逐帧检测中';
    $('scanMeter').classList.toggle('attention', result.alarm);
    if (!camera()) $('scanProgress').value = Math.min(1, t / player.duration);
  }
  async function start() {
    if (camera() && !stream) return openCamera();
    if (!ready() || busy) return;
    const token = generation,
      step = Number($('sampleStep').value),
      cam = camera();
    let base,
      nextFrame = null,
      sampling = true,
      lastTime = null;
    // 最多预取一帧。取帧时刻与推理耗时分离，慢请求不改写实际的时间间隔。
    async function sampleCamera(delay) {
      if (delay > 0) await pause(delay);
      if (!sampling || stop || generation !== token || !stream) return null;
      try {
        const at = performance.now(),
          wall = new Date();
        return { at, wall, blob: await takeFrame() };
      } catch (error) {
        return { error };
      }
    }
    let n = 0,
      id = '',
      failed = '',
      alerted = false;
    stop = false;
    if (!cam) player.pause();
    lock(true);
    $('scanMeter').hidden = false;
    $('sampleBox').hidden = true;
    $('scanMeter').classList.remove('attention');
    $('scanTitle').textContent = '正在读取第一帧…';
    $('scanCount').textContent = '';
    if (cam) $('scanProgress').removeAttribute('value');
    else $('scanProgress').value = 0;
    status(cam ? '实时检测中' : '正在从视频开头扫描…');
    try {
      while (!stop && generation === token) {
        let time = n * step;
        if (!cam) {
          if (time >= player.duration) break;
          if (Math.abs(player.currentTime - time) > 0.002 || player.seeking) {
            const sought = waitFor('seeked', token);
            player.currentTime = time;
            if (!(await sought)) break;
          }
          time = player.currentTime;
        }
        const body = fields();
        if (cam) {
          const frame = await (nextFrame || sampleCamera(0));
          if (!frame || stop || generation !== token) break;
          if (frame.error) throw frame.error;
          if (n === 0) {
            base = frame.at;
            body.set('recorded_at', localTime(frame.wall));
          }
          time = (frame.at - base) / 1000;
          body.append('frame', frame.blob, 'frame.jpg');
          nextFrame = sampleCamera(Math.max(0, step * 1000 - (performance.now() - frame.at)));
        } else {
          body.append('frame', await takeFrame(), 'frame.jpg');
        }
        if (stop || generation !== token) break;
        body.append('kind', mode());
        body.append('seconds', String(n === 0 ? 0 : time));
        body.append('id', id);
        const res = await request('/api/capture/frame', { method: 'POST', body });
        id = res.id;
        ++n;
        alerted ||= res.alarm;
        display(res, n, time);
        if (cam && lastTime !== null && time - lastTime > 1.1) {
          $('sampleDetail').textContent += ' · 取帧间隔较长，连续检测已中断';
        }
        lastTime = time;
      }
    } catch (e) {
      failed = e.message;
    } finally {
      sampling = false;
      nextFrame = null;
      if (n) {
        try {
          onResult(await request('/api/state'));
        } catch (e) {
          failed ||= e.message;
        }
      }
      const summary =
        (failed ? '检测中断' : stop ? '已停止' : '扫描完成') + ' · ' + n + ' 帧' + (alerted ? ' · 有待复核提示' : '');
      $('scanTitle').textContent = summary;
      if (!cam && !failed && !stop) $('scanProgress').value = 1;
      if (cam) $('scanProgress').value = 1;
      lock(false);
      if (disconnected) status(reconnectMessage, true);
      else status(failed || summary, Boolean(failed));
    }
  }
  $('snapshotBtn').addEventListener('click', snapshot);
  $('stopCapture').addEventListener('click', () => {
    stop = true;
    update();
  });
  $('cameraDevice').addEventListener('change', (e) => openCamera(e.target.value));
  $('releaseCamera').addEventListener('click', closeCamera);
  player.addEventListener('canplay', () => {
    if (enabled()) update();
  });
  window.addEventListener('pagehide', () => {
    if (enabled()) reset();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && camera() && (stream || opening)) closeCamera();
  });
  return {
    enabled,
    update,
    reset,
    start,
    chooseVideo,
    supported,
    toggle: () => (stream ? closeCamera() : openCamera()),
  };
};
