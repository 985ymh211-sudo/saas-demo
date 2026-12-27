// 图片压缩工具 · 扩展弹窗
const API = 'https://saas-demo-vyin.onrender.com';

const fileInput = document.getElementById('fileInput');
const drop = document.getElementById('drop');
const runBtn = document.getElementById('run');
const results = document.getElementById('results');
const quality = document.getElementById('quality');

let files = [];

drop.addEventListener('click', () => fileInput.click());
drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
drop.addEventListener('dragleave', () => drop.classList.remove('over'));
drop.addEventListener('drop', (e) => {
  e.preventDefault(); drop.classList.remove('over'); addFiles(e.dataTransfer.files);
});
fileInput.addEventListener('change', () => addFiles(fileInput.files));

quality.addEventListener('input', () => {
  document.getElementById('q').textContent = quality.value;
});

function addFiles(list) {
  for (const f of list) {
    if (f.type && f.type.indexOf('image/') === 0) files.push(f);
  }
  drop.querySelector('p').innerHTML = files.length
    ? '已选 <b>' + files.length + '</b> 张，点击可继续添加'
    : '拖拽图片到这里，或 <b>点击选择</b>';
  runBtn.disabled = files.length === 0;
}

function fmtSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / 1048576).toFixed(2) + ' MB';
}

async function loadQuota() {
  const el = document.getElementById('quota');
  try {
    const r = await fetch(API + '/usage');
    if (!r.ok) throw new Error();
    const u = await r.json();
    el.textContent = u.is_pro
      ? 'Pro 已解锁 · 无限处理'
      : '今日免费剩余 ' + u.remaining_today + ' / ' + u.free_daily_limit + ' 张';
  } catch (e) {
    el.textContent = '';
  }
}

runBtn.addEventListener('click', async () => {
  if (!files.length) return;
  const format = document.getElementById('format').value;
  const q = quality.value;
  results.innerHTML = '';
  runBtn.disabled = true;

  for (const f of files) {
    const row = document.createElement('div');
    row.className = 'row';
    row.textContent = f.name + ' · 压缩中…';
    results.appendChild(row);

    try {
      const fd = new FormData();
      fd.append('file', f);
      fd.append('target_format', format);
      fd.append('quality', q);
      const r = await fetch(API + '/images/process', { method: 'POST', body: fd });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        throw new Error(d.detail || ('失败（' + r.status + '）'));
      }
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const name = format === 'AUTO'
        ? f.name
        : f.name.replace(/\.[^.]+$/, '') + '.' + format.toLowerCase();

      row.innerHTML = '';
      row.appendChild(document.createTextNode(
        f.name + ' · ' + fmtSize(f.size) + ' → ' + fmtSize(blob.size) + ' '
      ));
      const a = document.createElement('a');
      a.href = url;
      a.download = name;
      a.textContent = '下载';
      row.appendChild(a);
    } catch (e) {
      row.className = 'row err';
      row.textContent = f.name + ' · ' + e.message;
    }
  }

  runBtn.disabled = false;
  loadQuota();
});

loadQuota();
