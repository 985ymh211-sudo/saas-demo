// 图片压缩工具 · Chrome 扩展后台（MV3 service worker）
// 右键网页图片 → 抓取图片 → 调线上压缩接口 → 下载压缩后的图

const API = 'https://saas-demo-vyin.onrender.com';

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: 'compress-image',
    title: '用图片压缩工具压缩',
    contexts: ['image'],
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== 'compress-image') return;
  if (!tab || !tab.id || !info.srcUrl) return;

  try {
    const blob = await grabImage(tab.id, info.srcUrl);
    const out = await compress(blob, 'AUTO', 80);
    await downloadBlob(out, info.srcUrl);
    notify('已压缩并开始下载');
  } catch (err) {
    notify('压缩失败：' + (err && err.message ? err.message : '未知错误'));
  }
});

// 在页面内抓取图片（同源 fetch，避免跨域问题），返回 Blob
async function grabImage(tabId, url) {
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    args: [url],
    func: async (imageUrl) => {
      const res = await fetch(imageUrl);
      const blob = await res.blob();
      const buf = new Uint8Array(await blob.arrayBuffer());
      let bin = '';
      const chunk = 0x8000;
      for (let i = 0; i < buf.length; i += chunk) {
        bin += String.fromCharCode(...buf.subarray(i, i + chunk));
      }
      return { b64: btoa(bin), type: blob.type || 'image/png' };
    },
  });
  const data = results && results[0] && results[0].result;
  if (!data || !data.b64) throw new Error('读取图片失败');
  const bytes = Uint8Array.from(atob(data.b64), (c) => c.charCodeAt(0));
  return new Blob([bytes], { type: data.type });
}

async function compress(blob, format, quality) {
  const fd = new FormData();
  fd.append('file', blob, 'image');
  fd.append('target_format', format);
  fd.append('quality', String(quality));
  const res = await fetch(API + '/images/process', { method: 'POST', body: fd });
  if (!res.ok) {
    let msg = '请求失败（' + res.status + '）';
    try {
      const d = await res.json();
      if (d && d.detail) msg = d.detail;
    } catch (e) {}
    throw new Error(msg);
  }
  return await res.blob();
}

async function downloadBlob(blob, srcUrl) {
  let base = 'image';
  try {
    const u = new URL(srcUrl);
    base = decodeURIComponent((u.pathname.split('/').pop() || 'image')).replace(/\.[^.]+$/, '');
  } catch (e) {}
  const ext = (blob.type.split('/')[1] || 'webp').replace('jpeg', 'jpg');
  const dataUrl = await blobToDataUrl(blob);
  await chrome.downloads.download({
    url: dataUrl,
    filename: base + '-compressed.' + ext,
  });
}

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(fr.result);
    fr.onerror = () => reject(new Error('生成下载文件失败'));
    fr.readAsDataURL(blob);
  });
}

function notify(message) {
  try {
    chrome.notifications.create({
      type: 'basic',
      iconUrl: 'icons/icon128.png',
      title: '图片压缩工具',
      message: message,
    });
  } catch (e) {}
}
