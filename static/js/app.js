(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const fall = document.body.dataset.mode === 'fall';
  const imageTypes = /\.(jpe?g|png|webp|bmp|gif|tiff?)$/i;
  const collator = new Intl.Collator('zh-CN', { numeric: true });
  const size = (bytes) =>
    bytes < 1024 * 1024 ? Math.max(1, Math.round(bytes / 1024)) + ' KB' : (bytes / 1024 / 1024).toFixed(1) + ' MB';
  const pct = (n) => Math.round(n * 100) + '%';
  const scoreText = (n) => (typeof n === 'number' ? pct(n) : '—');
  const media = $('sceneImg');
  let state = JSON.parse($('bootstrap').textContent);
  let inputMode = 'single';
  let files = [];
  let busy = false;
  let filter = 'all';
  let showBoxes = true;
  let frameIndex = -1;
  let objectIndex = 0;
  let noticeFor = null;
  let toastTimer;

  let region = null;
  let dragStart = null;
  let choosing = false;
  let comparison = 0;

  function currentRegion() {
    const event = state.selected;
    if (!event) return null;
    const frame = activeFrame(event);
    return region || frame?.track_box || candidates(event, frame)[fall ? 0 : objectIndex]?.norm || null;
  }

  function currentFrameNumber() {
    const event = state.selected;
    return event?.media_type === 'sequence' ? Math.max(0, event.frames.indexOf(activeFrame(event))) : 0;
  }

  function setChoosing(enabled) {
    choosing = enabled;
    $('markArea').setAttribute('aria-pressed', String(enabled));
    $('markArea').textContent = enabled ? '取消圈选' : '圈选区域';
    $('stage').classList.toggle('choosing', enabled);
    dragStart = null;
  }

  function resetComparison() {
    comparison++;
    region = null;
    setChoosing(false);
    $('compareNow').disabled = false;
    $('compareNote').textContent = fall
      ? '可核对坐下、蹲下、系鞋带或拍照下蹲等相似动作。'
      : '可核对雨伞、自拍杆、长面包或扇子等易混物。';
  }

  function imagePoint(evt) {
    const box = media.getBoundingClientRect();
    const scale = Math.min(box.width / media.naturalWidth, box.height / media.naturalHeight);
    const w = media.naturalWidth * scale,
      h = media.naturalHeight * scale;
    return [(evt.clientX - box.x - (box.width - w) / 2) / w, (evt.clientY - box.y - (box.height - h) / 2) / h].map(
      (x) => Math.max(0, Math.min(1, x))
    );
  }

  function paintRegion() {
    if (!region) return;
    const [x, y, r, b] = region;
    const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
    for (const [k, v] of Object.entries({
      x: x * media.naturalWidth,
      y: y * media.naturalHeight,
      width: (r - x) * media.naturalWidth,
      height: (b - y) * media.naturalHeight,
      class: 'manual-box',
    }))
      rect.setAttribute(k, v);
    $('overlay').append(rect);
  }

  $('markArea').addEventListener('click', () => {
    if (!media.complete || !media.naturalWidth) return;
    const wasChoosing = choosing;
    resetComparison();
    setChoosing(!wasChoosing);
    renderResult(state.selected);
    if (choosing) $('compareNote').textContent = '在图片上拖出矩形，然后点击“辅助核对”。黄色虚线代表人工选区。';
    renderOverlay();
  });
  $('stage').addEventListener('pointerdown', (e) => {
    if (!choosing || !e.isPrimary) return;
    e.preventDefault();
    $('stage').setPointerCapture(e.pointerId);
    dragStart = imagePoint(e);
  });
  $('stage').addEventListener('pointermove', (e) => {
    if (!dragStart || !e.isPrimary) return;
    const [x, y] = imagePoint(e),
      [a, b] = dragStart;
    region = [Math.min(x, a), Math.min(y, b), Math.max(x, a), Math.max(y, b)];
    renderOverlay();
  });
  $('stage').addEventListener('pointerup', (e) => {
    if (!dragStart || !e.isPrimary) return;
    setChoosing(false);
    if (
      !region ||
      (region[2] - region[0]) * media.naturalWidth < 4 ||
      (region[3] - region[1]) * media.naturalHeight < 4
    ) {
      resetComparison();
      $('compareNote').textContent = '选区太小，请重新圈选。';
    } else $('compareNote').textContent = '已选定区域，可辅助核对或人工补报。原始检测框和分数保持不变。';
    renderOverlay();
    renderResult(state.selected);
  });
  $('stage').addEventListener('pointercancel', () => {
    resetComparison();
    renderOverlay();
  });
  $('clearArea').addEventListener('click', () => {
    resetComparison();
    renderOverlay();
    renderResult(state.selected);
  });
  $('compareNow').addEventListener('click', async () => {
    const event = state.selected;
    const selected = currentRegion();
    if (!selected) {
      $('compareNote').textContent = '没有定位框。请先圈选画面中的可疑区域。';
      return;
    }
    setChoosing(false);
    const id = ++comparison;
    $('compareNow').disabled = true;
    $('compareNote').textContent = '正在本机分别核对局部和周边画面…';
    try {
      const result = await post('/api/events/' + encodeURIComponent(event.id) + '/compare', {
        region: selected,
        frame: currentFrameNumber(),
      });
      if (id !== comparison) return;
      $('compareNote').textContent =
        '局部更像“' +
        result.local +
        '”，周边更像“' +
        result.context +
        '”。' +
        (result.consistent ? '两次判断一致，请人工核实。' : '线索不足或判断有差异，请结合原图核实。') +
        ' 不改动初筛结果。';
    } catch (error) {
      if (id === comparison) $('compareNote').textContent = error.message;
    } finally {
      if (id === comparison) $('compareNow').disabled = false;
    }
  });

  function make(tag, text, className) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  function button(text, className, handler) {
    const el = make('button', text, className);
    el.type = 'button';
    el.addEventListener('click', handler);
    return el;
  }

  function tell(text, error = false) {
    clearTimeout(toastTimer);
    const el = $('toast');
    el.textContent = text;
    el.className = 'toast' + (error ? ' error' : '');
    el.hidden = false;
    toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 3800);
  }

  async function request(url, options) {
    const response = await fetch(url, options);
    const body = await response.json().catch(() => null);
    if (!response.ok || !body) throw new Error(body?.error || '本地请求失败（' + response.status + '）');
    return body;
  }

  function post(url, data) {
    return request(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
  }

  function apply(next) {
    resetComparison();
    if (
      state.selected?.id !== next.selected?.id ||
      state.settings.duration_threshold !== next.settings.duration_threshold
    ) {
      frameIndex = -1;
      objectIndex = 0;
    }
    state = next;
    render();
  }

  function renderHealth(model) {
    const ready = model?.loaded && !model.degraded;
    $('healthStatus').className = 'model-pill ' + (ready ? 'ready' : 'warn');
    $('healthStatus').title = model?.weights_name || model?.error || '';
    $('healthText').textContent = ready ? '本机模型就绪' : model?.loaded ? '模型部分可用' : '模型未就绪';
  }

  function setClock() {
    const now = new Date();
    $('clock').textContent = now.toLocaleTimeString('zh-CN', { hour12: false });
    $('clock').dateTime = now.toISOString();
  }

  function capabilityRows() {
    if (fall) {
      return Object.entries(state.exclude_labels || {}).map(([key, name]) => ({
        key,
        name:
          { exclude_sit: '坐下', exclude_squat: '蹲下 / 系鞋带', exclude_bend: '弯腰', exclude_photo: '拍照下蹲' }[
            key
          ] || name,
        supported: (state.supported_exclusions || []).includes(key),
        excluded: Boolean(state.settings[key]),
      }));
    }
    const names = ['exclude_umbrella', 'exclude_selfie_stick', 'exclude_bread', 'exclude_fan'];
    return names.map(
      (key, i) =>
        (state.confusables || []).find((x) => x.key === key) || {
          key,
          name: ['长柄雨伞', '自拍杆', '长面包', '手持扇子'][i],
          supported: false,
          excluded: true,
        }
    );
  }

  function renderCapabilities() {
    $('confusableList').replaceChildren(
      ...capabilityRows().map((row) => {
        const el = make('div', null, 'capability');
        el.append(
          make('span', row.name),
          make(
            'em',
            row.supported
              ? row.excluded
                ? row.key === 'exclude_bread'
                  ? '面包类排除'
                  : '已启用排除'
                : '排除关闭'
              : '可辅助核对',
            row.supported && row.excluded ? 'supported' : ''
          )
        );
        return el;
      })
    );
  }

  function recordLabel(event) {
    if (event.status === '已处置') return '复核完成';
    if (event.status === '已确认') return event.history?.[0]?.action === '人工补报疑似线索' ? '人工补报' : '人工确认';
    if (event.status === '误报') return '人工排除';
    if (event.posture === '待模型识别' || event.category === '待模型识别') return '模型未就绪';
    if (event.excluded) return '规则排除';
    if (fall && event.alarm_ready && event.media_type === 'sequence') return '持续倒地待核查';
    if (event.alarm_ready || (fall && event.manual_review_ready)) return '待人工复核';
    if (event.box || event.evidence_box) return '待核对候选';
    return '未触发提示';
  }

  function statusClass(label) {
    if (label === '人工确认' || label === '复核完成' || label === '规则排除' || label === '人工排除') return 'ready';
    if (label === '持续倒地待核查' || label === '待人工复核' || label === '待核对候选' || label === '模型未就绪')
      return 'warn';
    return '';
  }

  function bestScore(event) {
    if (fall && event.posture === '疑似倒地场景') return event.scene_conf;
    return event.conf > 0 ? event.conf : null;
  }

  function displayTime(event) {
    if (event.recorded_at) return event.recorded_at.replace('T', ' ');
    return event.time || '—';
  }

  function activeFrame(event) {
    if (event.media_type !== 'sequence') return null;
    if (frameIndex >= 0) return event.frames?.[frameIndex];
    return event.frames?.find((frame) => frame.src === event.evidence_frame) || event.frames?.[0];
  }

  function candidates(event, frame) {
    if (frame) return frame.detections || [];
    if (event.detections?.length) return event.detections;
    const box = event.box || event.evidence_box;
    return box
      ? [
          {
            norm: box,
            conf: event.conf,
            label: event.detected_label || event.category || event.posture,
            source_model: event.detection_source,
          },
        ]
      : [];
  }

  function renderOverlay() {
    const overlay = $('overlay');
    overlay.replaceChildren();
    const event = state.selected;
    const { naturalWidth: width, naturalHeight: height } = media;
    if (!event || media.hidden || !media.complete || !width || !height) return;
    $('imageResolution').textContent = width + ' × ' + height;
    overlay.setAttribute('viewBox', '0 0 ' + width + ' ' + height);
    if (!showBoxes) {
      paintRegion();
      return;
    }
    candidates(event, activeFrame(event)).forEach((item, index) => {
      if (!item.norm) return;
      const [x, y, x2, y2] = item.norm;
      const box = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      box.setAttribute('x', x * width);
      box.setAttribute('y', y * height);
      box.setAttribute('width', (x2 - x) * width);
      box.setAttribute('height', (y2 - y) * height);
      box.setAttribute(
        'class',
        'det-rect' +
          ((!fall && index === objectIndex) ||
          (fall && JSON.stringify(item.norm) === JSON.stringify(activeFrame(event)?.track_box))
            ? ' selected'
            : '') +
          (event.excluded ? ' confusable' : '')
      );
      overlay.append(box);
    });
    paintRegion();
  }

  function renderCrop() {
    if (fall) return;
    const event = state.selected;
    const picks = event ? candidates(event, null) : [];
    const selected = picks[objectIndex] || picks[0];
    const ready = selected?.norm && media.complete && media.naturalWidth && !media.hidden;
    $('cropCanvas').hidden = !ready;
    $('cropEmpty').hidden = Boolean(ready);
    $('cropOpen').disabled = !ready;
    $('cropCaption').textContent = selected ? scoreText(selected.conf) + ' · 检测框区域' : '实际检测框';
    $('cropCategory').textContent = selected ? selected.label || event.category : '目标类别 —';
    $('cropRatio').textContent = selected
      ? '区域占比 ' +
        ((selected.norm[2] - selected.norm[0]) * (selected.norm[3] - selected.norm[1]) * 100).toFixed(1) +
        '%'
      : '区域占比 —';
    $('cropSource').textContent =
      (selected?.source_model?.includes('局部补查')
        ? '局部补查'
        : selected?.source_model?.includes('高清')
          ? '高清复查'
          : selected?.source_model
            ? '整图模型'
            : '') + (selected?.verification_margin != null ? ' · 已核对外观' : '');
    $('objectChoices').replaceChildren(
      ...(picks.length > 1
        ? picks.map((item, i) => {
            const choice = button(
              '目标 ' + (i + 1) + ' · ' + scoreText(item.conf),
              i === objectIndex ? 'selected' : '',
              () => {
                resetComparison();
                objectIndex = i;
                renderOverlay();
                renderCrop();
                renderResult(event);
              }
            );
            choice.setAttribute('aria-pressed', String(i === objectIndex));
            return choice;
          })
        : [])
    );
    if (!ready) return;
    drawCrop($('cropCanvas'), selected.norm);
  }

  function drawCrop(canvas, norm) {
    if (canvas.id === 'cropCanvas') {
      const panel = canvas.parentElement;
      canvas.width = Math.max(1, panel.clientWidth * 2);
      canvas.height = Math.max(1, panel.clientHeight * 2);
    }
    const ctx = canvas.getContext('2d');
    const w = media.naturalWidth,
      h = media.naturalHeight,
      [x1, y1, x2, y2] = norm;
    const x = Math.max(0, x1 - (x2 - x1) * 0.12) * w;
    const y = Math.max(0, y1 - (y2 - y1) * 0.12) * h;
    const sw = Math.max(1, Math.min(1, x2 + (x2 - x1) * 0.12) * w - x);
    const sh = Math.max(1, Math.min(1, y2 + (y2 - y1) * 0.12) * h - y);
    const scale = Math.min(canvas.width / sw, canvas.height / sh);
    const tw = sw * scale,
      th = sh * scale;
    ctx.fillStyle = '#0e1926';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(media, x, y, sw, sh, (canvas.width - tw) / 2, (canvas.height - th) / 2, tw, th);
  }

  function renderTimeline(event, frame) {
    const frames = event?.media_type === 'sequence' ? event.frames || [] : [];
    $('timelineArea').hidden = !frames.length;
    const priorScroll = $('frameList').scrollLeft;
    $('timelineSummary').textContent = frames.length + ' 张 · 时间跨度 ' + (event?.sequence_span ?? '—') + ' 秒';
    $('frameList').replaceChildren(
      ...frames.map((item, i) => {
        const hit = (fall || item.target_kind === 'knife') && !item.repeat && item.conf >= state.settings.min_conf;
        const el = button('', 'frame-button' + (item === frame ? ' selected' : '') + (hit ? ' hit' : ''), () => {
          resetComparison();
          frameIndex = i;
          objectIndex = 0;
          renderPreview(event);
          renderResult(event);
          $('frameList').children[i]?.focus({ preventScroll: true });
        });
        const img = make('img');
        img.src = item.src;
        img.alt = '第 ' + (i + 1) + ' 张时序图片';
        img.loading = 'lazy';
        if (event.trigger_index === i) el.classList.add('first-trigger');
        el.append(
          img,
          make('span', item.time || '第 ' + (i + 1) + ' 张'),
          make(
            'span',
            !fall
              ? (item.category || '未检出') + (item.conf ? ' ' + pct(item.conf) : '')
              : item.repeat
                ? '重复图 · 中断'
                : i === event.trigger_index
                  ? '首次超过阈值'
                  : hit
                    ? '倒地 ' + pct(item.conf)
                    : item.scene_conf >= 0.9
                      ? '疑似场景'
                      : '未达倒地阈值'
          )
        );
        el.setAttribute('aria-pressed', String(item === frame));
        return el;
      })
    );
    const list = $('frameList');
    const selected = list.querySelector('.selected');
    list.scrollLeft =
      frameIndex >= 0
        ? priorScroll
        : selected
          ? Math.max(
              0,
              selected.getBoundingClientRect().left -
                list.getBoundingClientRect().left +
                list.scrollLeft -
                list.clientWidth / 2
            )
          : 0;
  }

  function renderPreview(event) {
    const frame = event ? activeFrame(event) : null;
    const src = frame?.src || (event?.media_type === 'video' ? event.evidence_frame || event.poster : event?.scene);
    $('emptyStage').hidden = Boolean(src);
    $('stage').classList.toggle('is-empty', !src);
    media.hidden = !src;
    $('stageLabel').hidden = !src;
    $('stageTime').hidden = !src;
    $('downloadEvidence').disabled = !src;
    $('assistPanel').hidden = !src;
    $('imageMeta').textContent = event?.capture_kind
      ? event.channel
      : event
        ? event.media_type === 'sequence'
          ? '时序图片'
          : event.media_type === 'video'
            ? '历史抽帧'
            : '单张图片'
        : '';
    $('stageLabel').textContent = event ? event.location || '未填写测试点位' : '';
    $('stageTime').textContent = event ? frame?.time || displayTime(event) : '';
    const frameDetail =
      frame && !fall
        ? frame.category + (frame.conf ? ' ' + pct(frame.conf) : '')
        : frame &&
          (frame.conf >= state.settings.min_conf
            ? '倒地候选 ' + pct(frame.conf)
            : frame.scene_conf >= 0.9
              ? '整图疑似场景'
              : '未达倒地阈值');
    $('previewCaption').textContent = event
      ? frame
        ? frameDetail + ' · ' + (frame.label || '')
        : '本机分析 · ' + (event.source && event.source !== '未填写' ? event.source : '未填写素材来源')
      : '上传后展示实际模型检测框与证据画面';
    if (src && media.getAttribute('src') !== src) {
      $('overlay').replaceChildren();
      $('imageResolution').textContent = '';
      media.src = src;
    }
    if (!src) {
      media.removeAttribute('src');
      $('overlay').replaceChildren();
      $('imageResolution').textContent = '';
    }
    const notice =
      !event?.capture_kind && event?.media_type === 'sequence' && event.status === '待复核'
        ? '同机位时序 · 仅按用户提供的记录时间估算。' +
          (event.repeat_count ? ' 有 ' + event.repeat_count + ' 张重复图，已中断计时。' : '')
        : event?.note || '';
    const shown =
      !fall && !event?.capture_kind && event?.target_kind === 'knife' && event.status === '待复核' && !event.degraded
        ? '已标出疑似目标。请核对原图和局部细节，检测分数不代表物品的管制属性。'
        : notice;
    $('notice').hidden = !shown;
    $('notice').textContent = shown;
    renderOverlay();
    renderTimeline(event, frame);
    renderCrop();
  }

  function renderDuration(event) {
    const limit = state.settings.duration_threshold || 10;
    const measured = event && ['sequence', 'video'].includes(event.media_type);
    const duration = measured ? Number(event.duration_s || 0) : 0;
    const allowed = measured && event.status === '待复核' && event.alarm_ready;
    $('durationRule').textContent = '阈值 ' + limit + ' 秒';
    $('duration').textContent = measured ? duration.toLocaleString('zh-CN', { maximumFractionDigits: 2 }) : '—';
    $('durationUnit').hidden = !measured;
    $('durationStatus').textContent = measured ? (duration > limit ? '持续超过阈值' : '尚未超过阈值') : '需要时序图片';
    $('durationStatus').className = 'neutral-text' + (duration > limit ? ' passed' : '');
    $('durationFill').style.width = Math.min(100, (duration / limit) * 100) + '%';
    $('durationNote').textContent = measured
      ? allowed
        ? '连续定位证据符合提示规则，请人工核查。'
        : '按相邻定位框和实际填写的间隔计算，中断后重新累计。'
      : '单张图片只能判断姿态。时序图片才提供持续时间证据。';
    const links = $('trackLinks');
    links.hidden = !measured || event.track_start == null;
    links.replaceChildren();
    if (!links.hidden) {
      const points = [
        ['起点', event.track_start],
        ['首次提示', event.trigger_index],
        ['末帧', event.track_end],
      ];
      for (const [name, index] of points) {
        if (index == null || (name === '末帧' && (index === event.trigger_index || index === event.track_start)))
          continue;
        const link = button(
          name + ' +' + event.frames[index].seconds + ' 秒',
          name === '首次提示' ? 'trigger-link' : '',
          () => {
            const frame = $('frameList').children[index];
            frame?.click();
            frame?.scrollIntoView({ block: 'nearest', inline: 'center' });
          }
        );
        links.append(link);
      }
      if (event.trigger_at)
        $('durationNote').textContent =
          '首次超过阈值的记录时间 ' + event.trigger_at.replace('T', ' ') + '。请核对是否为同一位置的人员。';
    }
    const observations = event && (activeFrame(event)?.observations || event.observations);
    const actionName = event?.action?.label;
    const otherLabels = (observations || [])
      .filter((x) => x.label && x.label !== actionName)
      .slice(0, 3)
      .map((x) => x.label);
    $('observationText').textContent = actionName
      ? '动作判别：' + actionName + (otherLabels.length ? ' · 其他提示 ' + otherLabels.join('、') : '')
      : '已识别的正常动作将在此展示。';
  }

  function actionButtons(event) {
    const actions = $('reviewActions');
    const pending = event?.status === '待复核';
    const available = event && event.posture !== '待模型识别' && event.category !== '待模型识别';
    const mayConfirm =
      pending &&
      available &&
      !region &&
      (fall
        ? event.manual_review_ready || event.alarm_ready
        : !event.excluded && (event.target_kind === 'knife' || event.alarm_ready));
    $('reasonField').hidden = !pending || !available;
    const reasons = state.review_reasons || [];
    const optionsList = [new Option('选填 · 选择正常情况', ''), ...reasons.map((s) => new Option(s, s))];
    if ($('reasonSelect').dataset.record !== (event?.id || '')) {
      $('reasonSelect').replaceChildren(...optionsList);
      $('reasonSelect').dataset.record = event?.id || '';
    }
    function action(text, key, style, enabled) {
      const el = button(text, style, async () => {
        try {
          const data = await post('/api/events/' + encodeURIComponent(event.id) + '/review', {
            action: key,
            region: currentRegion(),
            frame: currentFrameNumber(),
            reason: key === 'misreport' ? $('reasonSelect').value : '',
          });
          apply(data);
          tell('已保存人工复核记录');
        } catch (error) {
          tell(error.message, true);
        }
      });
      el.disabled = !enabled;
      return el;
    }
    if (!event || pending) {
      actions.replaceChildren(
        mayConfirm
          ? action('确认疑似提示', 'confirm', 'primary-button', true)
          : action('人工补报疑似线索', 'miss', 'primary-button', pending && available),
        action(mayConfirm ? '标记误报' : '人工排除', 'misreport', 'secondary-button', pending && available)
      );
      return;
    }
    const options = [action('撤回复核', 'reopen', 'secondary-button', true)];
    if (event.status === '已确认') options.unshift(action('标记复核完成', 'dispose', 'primary-button', true));
    actions.replaceChildren(...options);
  }

  function renderResult(event) {
    const status = event ? recordLabel(event) : '等待识别';
    const pick = !fall && event ? candidates(event, null)[objectIndex] : null;
    const objects = { knife: '刀具', 'kitchen knife': '菜刀', sword: '长刀', dagger: '匕首' };
    const category = event ? objects[pick?.label?.toLowerCase()] || event.posture || event.category || '未检出' : '';
    const sceneOnly =
      fall &&
      (event?.media_type === 'sequence'
        ? !activeFrame(event)?.conf && activeFrame(event)?.scene_conf >= 0.9
        : category === '疑似倒地场景');
    const active = event && activeFrame(event);
    const score = active
      ? (active.detections?.find((d) => JSON.stringify(d.norm) === JSON.stringify(active.track_box))?.conf ??
        (active.conf || (active.scene_conf >= 0.9 ? active.scene_conf : null)))
      : (pick?.conf ?? (event ? bestScore(event) : null));
    const threshold = sceneOnly ? 0.9 : Number(state.settings.min_conf || 0.25);
    $('resultState').textContent = status;
    $('resultState').className = 'result-state ' + statusClass(status);
    $('resultType').textContent = event ? (event.excluded ? '动作排除' : sceneOnly ? '整图分类' : '目标检测') : '—';
    const title =
      category === '倒地'
        ? '疑似倒地姿态'
        : category === '未检出'
          ? '未检出候选'
          : !fall && event?.target_kind === 'knife'
            ? '疑似' + category
            : category;
    $('verdict').textContent = event?.trigger_at ? '疑似持续倒地' : title || '尚未识别';
    $('verdictDetail').textContent = !event
      ? '上传图片后查看模型候选与复核条件。'
      : event.excluded
        ? fall
          ? '动作判别为正常动作，命中排除规则，未作为倒地提示。请核对原图确认。'
          : '当前检测结果命中易混物品排除规则。'
        : sceneOnly
          ? '整图出现疑似倒地线索，请核对实际人员与姿态。'
          : event.alarm_ready && event.status === '待复核' && (!pick || pick.conf >= threshold)
            ? '已达到当前初筛条件，请核查图片。'
            : category === '未检出'
              ? '本次推理没有返回对应目标候选。'
              : fall && event.media_type === 'image'
                ? '当前画面提供姿态证据，请结合场景人工复核。'
                : '查看检测证据并记录人工复核结论。';
    if (event?.trigger_at)
      $('verdictDetail').textContent = '请核对同一人员是否持续倒地及是否需要到场。首次超过阈值的画面可在下方回看。';
    if (active?.repeat) $('verdictDetail').textContent = '当前画面与前面的图片相同，不参与连续计时。';
    if (event?.posture_check && event.status === '待复核') {
      $('resultType').textContent = '动作复查';
      $('verdictDetail').textContent = '初筛和动作复查结果有分歧。请核对原图，若有人倒地可圈选后人工补报。';
    }
    if (event?.excluded && event.status === '待复核') {
      $('resultType').textContent = '动作排除';
      $('verdictDetail').textContent = '动作判别为正常动作，命中排除规则，未作为倒地提示。请核对原图确认。';
    }
    $('confidenceLabel').textContent = sceneOnly
      ? '整图分类分数'
      : pick
        ? '当前目标检测分数'
        : event?.media_type === 'sequence'
          ? '当前画面分数'
          : '检测置信度';
    $('confidence').textContent = scoreText(score);
    $('confidenceBar').setAttribute('aria-valuenow', String(Math.round((score || 0) * 100)));
    $('confidenceFill').style.width = pct(score || 0);
    $('thresholdMarker').style.left = pct(threshold);
    $('confidenceNote').textContent = (sceneOnly ? '整图提示阈值 ' : '当前复核阈值 ') + pct(threshold);
    const meta = [
      ['记录时间', event ? displayTime(event) : '—'],
      ['测试位置', event?.location || '—'],
      [
        '推理耗时',
        event?.inference_ms != null
          ? Math.round(event.inference_ms) + ' ms'
          : event?.id === noticeFor && state.elapsed_ms != null
            ? Math.round(state.elapsed_ms) + ' ms'
            : '—',
      ],
      ['时间来源', event?.time_source || (event ? '历史记录时间' : '—')],
    ];
    $('eventMeta').replaceChildren(
      ...meta.map(([key, value]) => {
        const row = make('div');
        row.append(make('dt', key), make('dd', value));
        return row;
      })
    );
    if (fall) renderDuration(event);
    renderCapabilities();
    actionButtons(event);
  }

  function renderRecords() {
    const events = state.events || [];
    const pending = events
      .filter((e) => ['持续倒地待核查', '待人工复核', '待核对候选'].includes(recordLabel(e)))
      .sort((a, b) => Number(b.alarm_ready) - Number(a.alarm_ready) || (bestScore(b) || 0) - (bestScore(a) || 0));
    const reviewed = events.filter((e) => e.status !== '待复核');
    $('statTotal').textContent = events.length;
    $('statPending').textContent = pending.length;
    $('statReviewed').textContent = reviewed.length;
    $('recordCount').textContent = events.length + ' 条';
    const current = { all: events, pending, reviewed }[filter];
    $('recordFilters').replaceChildren(
      ...[
        ['all', '全部'],
        ['pending', '待核查'],
        ['reviewed', '已复核'],
      ].map(([key, name]) => {
        const el = button(name, key === filter ? 'active' : '', () => {
          filter = key;
          renderRecords();
        });
        el.setAttribute('aria-pressed', String(key === filter));
        return el;
      })
    );
    $('recordEmpty').hidden = current.length > 0;
    $('recordEmpty').textContent =
      filter === 'all' ? '暂无记录，完成一次图片识别后将显示结果。' : '当前筛选下暂无记录。';
    $('recordsBody').replaceChildren(
      ...current.map((event) => {
        const tr = make('tr', null, event.id === state.selected?.id ? 'selected' : '');
        const figure = make('div', null, 'record-figure');
        const src = event.poster || (event.media_type === 'video' ? event.evidence_frame : event.scene);
        if (src) {
          const img = make('img');
          img.src = src;
          img.alt = '';
          img.loading = 'lazy';
          figure.append(img);
        }
        const ref = make('span', event.id);
        ref.append(make('small', displayTime(event)));
        figure.append(ref);
        const status = recordLabel(event);
        const view = button(event.id === state.selected?.id ? '查看画面' : '查看', 'text-button', async () => {
          try {
            if (event.id !== state.selected?.id) apply(await post('/api/select', { id: event.id }));
            $('stage').scrollIntoView({ block: 'center', behavior: 'smooth' });
          } catch (error) {
            tell(error.message, true);
          }
        });
        for (const child of [
          figure,
          event.location || '—',
          event.posture || event.category || '—',
          scoreText(bestScore(event)),
          make('span', status, 'badge ' + statusClass(status)),
          view,
        ]) {
          const cell = make('td', typeof child === 'string' ? child : null);
          if (typeof child !== 'string') cell.append(child);
          tr.append(cell);
        }
        return tr;
      })
    );
    const history = state.selected?.history || [];
    $('reviewLog').hidden = !history.length;
    $('logItems').replaceChildren(
      ...history.map((item) => {
        const line = make('li', [item.time, item.action, item.note].filter(Boolean).join(' · '));
        if (item.region && item.region.length === 4) {
          line.append(
            button('回看复核区域', 'text-button', () => {
              resetComparison();
              frameIndex = item.frame || 0;
              region = item.region;
              $('compareNote').textContent = '黄色虚线表示当时复核的范围。点击还原可返回当前检测框。';
              renderPreview(state.selected);
              renderResult(state.selected);
              $('stage').scrollIntoView({ block: 'center' });
            })
          );
        }
        return line;
      })
    );
    $('clearBtn').disabled = !events.length;
  }

  function render() {
    resetComparison();
    renderHealth(state.model);
    renderPreview(state.selected);
    renderResult(state.selected);
    renderRecords();
  }

  const capture = window.createCaptureInput({
    $,
    fall,
    mode: () => inputMode,
    request,
    tell,
    setBusy: (active) => {
      busy = active;
      for (const el of $('inputMode').querySelectorAll('button')) el.disabled = active;
    },
    onResult: (next) => {
      frameIndex = -1;
      objectIndex = 0;
      filter = 'all';
      noticeFor = next.selected?.id;
      apply(next);
    },
  });
  function setMode(next) {
    if (busy || next === inputMode) return;
    capture.reset();
    inputMode = next;
    files = [];
    for (const tab of $('inputMode').querySelectorAll('button')) {
      tab.classList.toggle('active', tab.dataset.mode === next);
      tab.setAttribute('aria-pressed', String(tab.dataset.mode === next));
    }
    $('uploadStatus').textContent = '';
    refreshInput();
  }

  function refreshInput() {
    const sequence = inputMode === 'sequence';
    $('fileInput').multiple = sequence;
    $('fileInput').accept =
      inputMode === 'video'
        ? 'video/*,.mp4,.webm,.mov,.m4v,.mkv,.avi,.ogv'
        : 'image/*,.jpg,.jpeg,.png,.bmp,.webp,.gif,.tif,.tiff';
    if (fall) {
      $('sequenceSettings').hidden = !sequence;
      const interval = Number($('intervalInput').value);
      const threshold = state.settings.duration_threshold || 10;
      $('sequenceHint').textContent =
        '同一机位的连续图片会按文件名自然排序。当前阈值 ' +
        threshold +
        ' 秒，至少需要 ' +
        (Math.floor(threshold / interval) + 2) +
        ' 张图片。';
      $('pendingFiles').replaceChildren(...(sequence ? files.map((file) => make('li', file.name)) : []));
    }
    $('locationInput').required = sequence;
    $('timeInput').required = sequence;
    if (capture.enabled()) {
      capture.update();
      return;
    }
    $('fileTitle').textContent =
      files.length === 1
        ? files[0].name
        : files.length
          ? '已选择 ' + files.length + ' 张时序图片'
          : sequence
            ? '点击选择或拖入时序图片'
            : '点击选择或拖入图片';
    $('fileSub').textContent = files.length
      ? size(files.reduce((sum, f) => sum + f.size, 0))
      : 'JPG、PNG、WEBP 等常见格式';
    $('locationRequirement').textContent = sequence ? '必填' : '选填';
    $('timeRequirement').textContent = sequence ? '首张 · 必填' : '选填';
    $('locationInput').required = sequence;
    $('timeInput').required = sequence;
    $('startBtn').disabled = busy || files.length < (sequence ? 2 : 1);
    $('startText').textContent = busy ? '识别中…' : '开始识别';
    $('dropzone').disabled = busy;
    $('uploadStatus').className = '';
  }

  function setFiles(list) {
    if (busy || !list.length) return;
    const selected = Array.from(list);
    if (selected.length === 1 && capture.supported(selected[0])) {
      setMode('video');
      return capture.chooseVideo(selected[0]);
    }
    if (capture.enabled() && selected.every((file) => imageTypes.test(file.name))) setMode('single');
    if (selected.some((file) => !imageTypes.test(file.name))) {
      tell('请选择受支持的静态图片文件', true);
      return;
    }
    if (selected.some((file) => !file.size || file.size > 20 * 1024 * 1024)) {
      tell('每张图片需非空且不超过 20 MB', true);
      return;
    }
    if (inputMode === 'single' && selected.length > 1) {
      tell('单张图片模式一次请选择一张图片', true);
      return;
    }
    if (selected.length > 122 || selected.reduce((sum, f) => sum + f.size, 0) > 180 * 1024 * 1024) {
      tell('时序图片最多 122 张，合计不超过 180 MB', true);
      return;
    }
    files = selected.sort((a, b) => collator.compare(a.name, b.name));
    $('uploadStatus').textContent = '';
    refreshInput();
  }

  async function start() {
    if ($('startBtn').disabled) return;
    if (capture.enabled()) return capture.start();
    const sequence = inputMode === 'sequence';
    if (sequence && !($('locationInput').value.trim() && $('timeInput').value)) {
      tell('时序识别请填写同一测试点位与第一张图片记录时间', true);
      return;
    }
    const data = new FormData();
    files.forEach((file) => data.append(sequence ? 'files' : 'file', file));
    data.append('location', $('locationInput').value.trim());
    data.append('recorded_at', $('timeInput').value);
    data.append('source', $('sourceInput').value);
    let progressTimer = null;
    let watching = sequence;
    $('earlyPrompt').hidden = true;
    if (sequence) {
      const job = crypto.randomUUID();
      data.append('job', job);
      data.append('interval', $('intervalInput').value);
      async function monitor() {
        try {
          const data = await request('/api/sequence_progress/' + job, { cache: 'no-store' });
          if (!watching) return;
          if (data.total) $('uploadStatus').textContent = '已核对 ' + data.count + ' / ' + data.total + ' 张';
          if (data.first && $('earlyPrompt').hidden) {
            $('earlyImage').src = data.first.src;
            $('earlyText').textContent =
              data.first.location +
              ' · ' +
              data.first.time.replace('T', ' ') +
              ' · 连续 ' +
              data.first.duration +
              ' 秒。正在核对后续图片。';
            $('earlyPrompt').hidden = false;
          }
        } catch {
          /* 进度读取失败时，主请求仍可正常返回。 */
        }
        if (watching) progressTimer = setTimeout(monitor, 400);
      }
      progressTimer = setTimeout(monitor, 400);
    }
    busy = true;
    refreshInput();
    $('uploadStatus').textContent = sequence ? '正在逐张推理并计算持续时间…' : '正在本机推理…';
    let failed = false;
    try {
      const next = await request(sequence ? '/api/upload_sequence' : '/api/upload', { method: 'POST', body: data });
      noticeFor = next.selected?.id;
      filter = 'all';
      apply(next);
      $('uploadStatus').textContent = '已完成 · ' + recordLabel(next.selected);
    } catch (error) {
      failed = true;
      $('uploadStatus').textContent = error.message;
      tell(error.message, true);
    } finally {
      watching = false;
      clearTimeout(progressTimer);
      $('earlyPrompt').hidden = true;
      busy = false;
      refreshInput();
      if (failed) $('uploadStatus').className = 'error';
    }
  }

  function openSettings() {
    $('confRange').value = Math.round(state.settings.min_conf * 100);
    $('confVal').textContent = Number(state.settings.min_conf).toFixed(2);
    if (fall) {
      $('durRange').value = state.settings.duration_threshold;
      $('durVal').textContent = state.settings.duration_threshold + ' 秒';
    }
    const available = fall ? capabilityRows() : state.confusables || capabilityRows();
    $('settingsExclusions').replaceChildren(
      ...available.map((item) => {
        const row = make('label');
        const box = make('input');
        box.type = 'checkbox';
        box.checked = item.excluded;
        box.disabled = !item.supported;
        box.dataset.key = item.key;
        row.append(box, make('span', item.name), make('em', item.supported ? '模型支持' : '模型未区分'));
        return row;
      })
    );
    $('settingsDialog').showModal();
  }

  async function saveSettings(reset) {
    const data = {};
    if (fall) data.duration_threshold = reset ? 10 : Number($('durRange').value);
    data.min_conf = reset ? 0.25 : Number($('confRange').value) / 100;
    $('settingsExclusions')
      .querySelectorAll('input:not(:disabled)')
      .forEach((el) => {
        data[el.dataset.key] = reset || el.checked;
      });
    try {
      apply(await post('/api/settings', data));
      $('settingsDialog').close();
      refreshInput();
      tell(reset ? '已恢复默认规则' : '规则已保存');
    } catch (error) {
      tell(error.message, true);
    }
  }

  function openAudit() {
    const model = state.model;
    const ready = model?.loaded && !model.degraded;
    const counts = ready ? state.audit_counts : null;
    const sample = counts?.stress;
    const title = fall ? '跌倒检测' : '刀具检测';
    const rate = (part, total) => (total > 0 && Number.isFinite(part) ? ((100 * part) / total).toFixed(1) + '%' : '—');
    const breakdown = (part, total) => (total > 0 ? part + '/' + total : '暂无样本');
    $('auditSubtitle').textContent = [title, counts?.tested_on, '本机离线测试'].filter(Boolean).join(' · ');
    $('testOverview').hidden = !counts;
    $('testScenarios').hidden = !sample;
    $('testEmpty').hidden = Boolean(counts);
    $('testEmpty').textContent = ready
      ? '当前配置没有对应的测试记录。恢复默认规则后可查看已有结果。'
      : '模型未完整加载，暂时无法核对测试结果。';
    $('testMetrics').replaceChildren();
    $('auditRows').replaceChildren();
    $('testTotal').textContent = '';
    $('testContext').textContent = '';
    $('testNote').textContent = '';
    if (counts) {
      const { tp, tn, fp, fn, total, localized } = counts;
      const positive = tp + fn;
      $('testTotal').textContent = '共 ' + total + ' 张';
      const metrics = [
        ['准确率', tp + tn, total, '判断正确'],
        ['精确率', tp, tp + fp, '提示正确'],
        ['召回率', tp, positive, '检出目标'],
        ['误报率', fp, fp + tn, '错误提示'],
      ];
      for (const [name, part, size, meaning] of metrics) {
        const item = make('div');
        item.append(make('dt', name), make('dd', rate(part, size)), make('dd', meaning + ' ' + breakdown(part, size)));
        $('testMetrics').append(item);
      }
      $('testContext').textContent = fall
        ? positive + ' 张倒地图片中，' + localized + ' 张有定位框，' + (tp - localized) + ' 张仅有整图提示。'
        : positive + ' 张含刀具图片中，' + localized + ' 张至少有一个框与标注框的交并比达到 50%。';
    }
    if (sample) {
      const scenarios = fall
        ? [
            ['正常动作误报', sample.false_actions, sample.actions, '坐下、蹲下、系鞋带和蹲拍图片'],
            ['倒地画面检出', sample.pose_hits, sample.pose_frames, '模拟跌倒和日常活动中的倒地帧'],
            ['非倒地画面误报', sample.normal_hits, sample.normal_frames, '标注为非倒地的画面，已排除过渡帧'],
            ['模拟跌倒帧检出', sample.hits, sample.positive, '仅统计模拟跌倒中的倒地帧'],
          ]
        : [
            ['手持刀具检出', sample.hit, sample.handheld, '手持刀具的合成远景图片'],
            ['远景正确定位', sample.located, sample.handheld, '同组图片中，检测框与标注框交并比达到 50%'],
            ['易混物误报', sample.fp, sample.negative, '雨伞、自拍杆、长面包和扇子'],
            ['自拍杆误报', sample.selfie_fp, sample.selfies, '仅统计易混物中的自拍杆'],
            [
              '一秒内完成',
              sample.on_time,
              sample.total,
              '从上传到返回结果，95% 的请求在 ' + (sample.p95 / 1000).toFixed(2) + ' 秒内完成',
            ],
          ];
      const cross = sample.cross;
      if (cross && fall) {
        scenarios.push(
          ['新录像倒地提示', cross.post_hits, cross.positive, '跌倒动作结束后至少有一帧提示的录像，各片段只计一次'],
          ['新录像非跌倒时段提示', cross.normal_hits, cross.normal, '跌倒前及无跌倒录像的采样帧，含整图提示'],
          ['无跌倒录像误报警', cross.negative_alerts, cross.negative, '整段录像中触发持续倒地告警的比例']
        );
      } else if (cross) {
        scenarios.push(
          ['新图片检出', cross.hits, cross.positive, '含刀具的合成图及公开图片'],
          ['新图片正确定位', cross.located, cross.positive, '至少一个检测框与标注框交并比达到 50%'],
          ['新图片误报', cross.fp, cross.negative, '餐具、雨伞、面包和球棒等对照图']
        );
      }
      for (const [name, part, total, description] of scenarios) {
        if (!Number.isFinite(part) || !Number.isFinite(total)) continue;
        const row = make('tr');
        const label = make('th', name);
        label.scope = 'row';
        const result = make('td');
        result.append(make('strong', rate(part, total)), make('span', breakdown(part, total)));
        row.append(label, result, make('td', description));
        $('auditRows').append(row);
      }
      $('testNote').textContent = fall
        ? sample.clips +
          ' 段视频中，标注的倒地时间最长为 ' +
          sample.max_span +
          ' 秒，未超过当前的 ' +
          state.settings.duration_threshold +
          ' 秒门槛。持续倒地的报警召回率和响应时间仍待验证。'
        : '手持远景仍容易漏检。请放大人物手部核对，发现遗漏时可圈选区域并人工补报。';
    }
    $('modelInfo').open = false;
    $('modelDevice').textContent = ready ? (model.device === 'cuda' ? 'GPU' : 'CPU') : '未完整加载';
    $('modelDetails').textContent = model?.weights_name || '暂无可用模型';
    $('auditDialog').showModal();
    $('testBody').scrollTop = 0;
  }

  function saveEvidence() {
    const event = state.selected;
    if (!event || !media.complete || !media.naturalWidth) {
      tell('请等待证据图片加载完成', true);
      return;
    }
    const canvas = document.createElement('canvas');
    const scale = Math.min(1, 1500 / Math.max(media.naturalWidth, media.naturalHeight));
    const w = Math.round(media.naturalWidth * scale),
      h = Math.round(media.naturalHeight * scale);
    const frame = activeFrame(event);
    const box = currentRegion();
    const pick = !fall && candidates(event, null)[objectIndex];
    const showCrop = !fall && box;
    const panel = showCrop ? 310 : 0;
    const sceneHeight = Math.max(h, showCrop ? 270 : 100);
    canvas.width = Math.max(w + panel, 740);
    canvas.height = sceneHeight + 148;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#0e1926';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    const left = (canvas.width - panel - w) / 2,
      top = (sceneHeight - h) / 2;
    ctx.drawImage(media, left, top, w, h);
    ctx.font = '16px "Microsoft YaHei", sans-serif';
    if (box) {
      const [x, y, r, b] = box;
      ctx.strokeStyle = region ? '#ffc24d' : '#4fd6b8';
      ctx.lineWidth = Math.max(2, Math.round(w / 470));
      if (region) ctx.setLineDash([7, 4]);
      ctx.strokeRect(left + x * w, top + y * h, (r - x) * w, (b - y) * h);
      if (showCrop) {
        const cw = (r - x) * media.naturalWidth,
          ch = (b - y) * media.naturalHeight;
        const ratio = Math.min(280 / cw, (sceneHeight - 62) / ch);
        const cx = canvas.width - panel / 2;
        ctx.drawImage(
          media,
          x * media.naturalWidth,
          y * media.naturalHeight,
          cw,
          ch,
          cx - (cw * ratio) / 2,
          (sceneHeight - 36 - ch * ratio) / 2,
          cw * ratio,
          ch * ratio
        );
        ctx.fillStyle = '#dbe6f0';
        ctx.fillText(region ? '人工圈选区域' : '目标 ' + (objectIndex + 1) + ' · 原图局部', cx - 125, sceneHeight - 18);
      }
    }
    ctx.fillStyle = '#fff';
    const frameLabel =
      frame && !fall
        ? pick?.label || frame.category
        : frame &&
          (frame.repeat
            ? '重复图 · 中断计时'
            : frame.conf >= state.settings.min_conf
              ? '倒地候选'
              : frame.scene_conf >= 0.9
                ? '疑似倒地场景'
                : '未达倒地阈值');
    const target = frame?.detections?.find((d) => JSON.stringify(d.norm) === JSON.stringify(box));
    const value =
      frame && !fall
        ? (pick?.conf ?? frame.conf)
        : frame
          ? (target?.conf ??
            (frame.conf >= state.settings.min_conf ? frame.conf : frame.scene_conf >= 0.9 ? frame.scene_conf : null))
          : (pick?.conf ?? bestScore(event));
    const label = region
      ? '人工圈选 · 无机器分数'
      : (frameLabel || pick?.label || event.posture || event.category || '未检出') + ' · ' + scoreText(value);
    const lines = [
      '人工复核提示 · ' + label + '    ' + recordLabel(event) + '    ' + event.id,
      '测试位置 ' +
        (event.location || '未填写') +
        '    记录 ' +
        displayTime(event) +
        '    ' +
        (event.time_source || '') +
        (event.capture_kind ? ' · ' + event.channel : ''),
      frame && !fall
        ? '画面 ' + frame.time + '    ' + frame.label + '    ' + (region ? '人工选区' : pick?.source_model || '')
        : frame
          ? '画面 ' +
            frame.time +
            '    连续候选 ' +
            event.duration_s +
            ' 秒    ' +
            (event.trigger_at ? '首次超过阈值 ' + event.trigger_at.replace('T', ' ') : '未超过时长阈值')
          : '素材 ' +
            (event.source || '未填写') +
            '    ' +
            (region ? '人工选区仅供核对' : pick?.source_model || '单图仅供初筛'),
      '复核记录    ' + (event.history?.[0]?.note || '待人工核查'),
      '仅在本机辅助核查 · 不作身份判断或自动处置' + (event.source === 'AI 生成图片' ? ' · AI 生成图片' : ''),
    ];
    lines.forEach((line, i) => ctx.fillText(line, 14, sceneHeight + 26 + 25 * i, canvas.width - 28));
    canvas.toBlob((blob) => {
      if (!blob) return tell('未能生成提示截图', true);
      const url = URL.createObjectURL(blob);
      const link = make('a');
      link.href = url;
      link.download = event.id + '-提示截图.png';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, 'image/png');
  }

  const browse = () => {
    if (busy) return;
    if (inputMode === 'camera') capture.toggle();
    else $('fileInput').click();
  };
  $('dropzone').addEventListener('click', browse);
  $('emptyUpload').addEventListener('click', () => {
    if (capture.enabled()) setMode('single');
    browse();
  });
  $('fileInput').addEventListener('change', (event) => {
    setFiles(event.target.files);
    event.target.value = '';
  });
  for (const kind of ['dragenter', 'dragover', 'dragleave', 'drop']) {
    $('dropzone').addEventListener(kind, (event) => {
      event.preventDefault();
      $('dropzone').classList.toggle('drag', kind === 'dragenter' || kind === 'dragover');
      if (kind === 'drop') setFiles(event.dataTransfer.files);
    });
  }
  $('inputMode').addEventListener('click', (e) => {
    const tab = e.target.closest('button[data-mode]');
    if (tab) setMode(tab.dataset.mode);
  });
  if (fall) {
    $('intervalInput').addEventListener('change', refreshInput);
    $('durRange').addEventListener('input', () => {
      $('durVal').textContent = $('durRange').value + ' 秒';
    });
  }

  $('startBtn').addEventListener('click', start);
  $('boxToggle').addEventListener('click', () => {
    showBoxes = !showBoxes;
    $('boxToggle').classList.toggle('active', showBoxes);
    $('boxToggle').setAttribute('aria-pressed', String(showBoxes));
    renderOverlay();
  });
  $('downloadEvidence').addEventListener('click', saveEvidence);
  $('settingsOpen').addEventListener('click', openSettings);
  $('rulesShortcut').addEventListener('click', openSettings);
  $('auditOpen').addEventListener('click', openAudit);
  $('auditClose').addEventListener('click', () => $('auditDialog').close());
  if (!fall) {
    $('cropOpen').addEventListener('click', () => {
      const picks = candidates(state.selected, null),
        selected = picks[objectIndex] || picks[0];
      if (!selected?.norm || !media.naturalWidth) return;
      $('largeCropCaption').textContent =
        (selected.label || state.selected.category) + ' · ' + scoreText(selected.conf) + ' · ' + state.selected.id;
      drawCrop($('largeCrop'), selected.norm);
      $('cropDialog').showModal();
    });
  }
  $('settingsReset').addEventListener('click', () => saveSettings(true));
  $('settingsSave').addEventListener('click', () => saveSettings(false));
  $('confRange').addEventListener('input', () => {
    $('confVal').textContent = (Number($('confRange').value) / 100).toFixed(2);
  });

  $('refreshBtn').addEventListener('click', async () => {
    try {
      apply(await request('/api/state'));
      tell('复核记录已刷新');
    } catch (error) {
      tell(error.message, true);
    }
  });
  $('clearBtn').addEventListener('click', async () => {
    if (!window.confirm('清空本次工作台中的所有复核记录？')) return;
    try {
      apply(await post('/api/reset', {}));
      tell('复核记录已清空');
    } catch (error) {
      tell(error.message, true);
    }
  });

  if (!fall)
    new ResizeObserver(() => {
      const chosen = state.selected && candidates(state.selected, null)[objectIndex];
      if (chosen?.norm && media.complete && media.naturalWidth) drawCrop($('cropCanvas'), chosen.norm);
    }).observe($('cropCanvas').parentElement);
  media.addEventListener('load', () => {
    renderOverlay();
    renderCrop();
  });
  media.addEventListener('error', () => {
    $('previewCaption').textContent = '证据图片暂时无法加载';
  });
  function syncTheme() {
    const dark = document.documentElement.getAttribute('data-theme') === 'dark';
    $('themeLabel').textContent = dark ? '浅色' : '深色';
    $('themeToggle').setAttribute('aria-pressed', String(dark));
    if (state.selected) {
      renderCrop();
    }
  }
  $('themeToggle').addEventListener('click', () => {
    const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try {
      localStorage.setItem('saig.theme', next);
    } catch {
      /* 本地存储不可用时仅本次会话生效。 */
    }
    syncTheme();
  });
  syncTheme();
  setClock();
  setInterval(setClock, 1000);
  setInterval(async () => {
    try {
      renderHealth((await request('/api/health')).model);
    } catch {
      renderHealth(null);
    }
  }, 15000);
  refreshInput();
  render();
})();
