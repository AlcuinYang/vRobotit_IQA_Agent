// Scores are already normalised by Hub. Never treat unavailable measurements as zero.
export const grades = ["未见明显异常", "需复核", "高风险"];
export const insufficient = "证据不足";
export function screening(row) {
  const exposure = row.scores.find(s => s.key === "exposure");
  const clarity = row.scores.find(s => s.key === "clarity");
  const reasons = [], issues = [];
  for (const [s, label] of [[exposure,"曝光"], [clarity,"清晰度"]]) {
    if (s?.mock) {
      reasons.push(label + "仅有演示分数");
      issues.push("演示分数");
    } else if (!Number.isFinite(s?.score)) {
      reasons.push(label + (s ? "未取得结果" : "未评估"));
      issues.push("缺少指标");
    } else if (s.score < 80 || (s === exposure && /偏暗|偏亮|过曝|欠曝/.test(s.direction))) {
      const reason = s === clarity ? "清晰度偏低" : s.direction || "曝光需核对";
      reasons.push(reason + " " + s.score);
      issues.push(s === clarity ? "清晰度" : "曝光");
    }
  }
  // Conservative, reviewable triage. A global low score cannot establish subject failure.
  const severe = [exposure, clarity].some(s => Number.isFinite(s?.score) && s.score < 40);
  const incomplete = row.error || issues.includes("缺少指标") || issues.includes("演示分数");
  const category = severe ? 2 : reasons.length ? 1 : 0;
  return { grade: incomplete ? insufficient : grades[category], issues, reason: row.error || reasons.join(" · ") || "曝光和清晰度均达到 80" };
}

export function prepareReview(review) {
  for (const row of review.rows) {
    row.name = row.path.split(/[\\/]/).pop().replace(/^[a-f0-9]{8}-/, "");
    const stem = row.name.replace(/\.[^.]+$/, "");
    const split = stem.indexOf("__");
    row.scene = split > 0 ? stem.slice(0,split) : "";
    row.device = split > 0 ? stem.slice(split+2) : stem;
    if (review.kind === "screening") {
      // A previous selection verdict is not a measurement of technical risk.
      if (row.manual && !grades.includes(row.manual)) {
        row.legacyManual = row.manual;
        delete row.manual;
      }
      Object.assign(row, screening(row));
    }
  }
  review.metrics = [...new Map(review.rows.flatMap(r => r.scores.map(s => [s.key, s.name])))]
    .map(([key,name]) => ({key,name}));
  review.excluded = [];
  return review;
}

export function rankedGroups(review) {
  const byScene = new Map(), devices = new Set();
  for (const row of review.rows) {
    const scene = row.scene.trim();
    if (!byScene.has(scene)) byScene.set(scene, []);
    byScene.get(scene).push(row);
    if (scene) devices.add(row.device.trim());
  }
  return [...byScene].map(([scene, rows]) => {
    const names = new Set(rows.map(r => r.device.trim()));
    const missing = [...devices].filter(d => !names.has(d));
    const keys = review.metrics.map(m => m.key).filter(key => {
      const scores = rows.map(r => r.scores.find(s => s.key === key));
      return !review.excluded.includes(key) && scores.every(s => Number.isFinite(s?.score))
        && new Set(scores.map(s => JSON.stringify([s.source,s.mock]))).size === 1;
    });
    let reason = "";
    if (!scene) reason = "请核对同场景关系后再排名";
    else if (!names.size || names.has("") || names.size !== rows.length) reason = "机型或版本为空或重复，请核对";
    else if (missing.length) reason = "缺少对应样张：" + missing.join("、");
    else if (rows.length < 2) reason = "不足两款机型";
    else if (!keys.length) reason = "无共同可用的同源指标";
    const entries = rows.map(row => ({
      row, mean: reason ? null : keys.reduce((sum,k)=>sum+row.scores.find(s=>s.key===k).score,0)/keys.length
    })).sort((a,b)=>b.mean-a.mean);
    for (const [i,e] of entries.entries()) {
      e.rank = reason ? null : i && entries[i-1].mean === e.mean ? entries[i-1].rank : i+1;
    }
    return {scene, rows, entries, reason, keys};
  });
}

export function setRules(review, excluded) {
  const before = rankedGroups(review).flatMap(g => g.entries);
  review.excluded = excluded;
  const changes = [];
  for (const g of rankedGroups(review)) for (const e of g.entries) {
    const old = before.find(x => x.row.path === e.row.path)?.rank;
    if (old && e.rank && old !== e.rank) changes.push(g.scene + " " + e.row.device + " " + old + "→" + e.rank);
  }
  review.change = changes.join("，") || "没有可报告的名次变化";
}

// Explicit requests to re-score the current comparison can reuse all saved measurements.
export function rerank(review, text) {
  if (!review || !/排名|排序|重排|哪款.*好/.test(text)) return "";
  if (/噪声|噪点|细节保留|暗部|人脸|局部/.test(text))
    return "现有整图分数无法支持这项局部或专项排名，原排名未更改。";
  const requested = review.metrics.filter(m=>text.includes(m.name)).map(m=>m.key);
  const drop = /去掉|排除|不考虑|忽略|取消/.test(text);
  const only = /只(?:看|按|考虑|保留)/.test(text);
  if (!(drop || only) || !requested.length) return "";
  const excluded = drop ? [...new Set([...review.excluded,...requested])] :
    review.metrics.filter(m=>!requested.includes(m.key)).map(m=>m.key);
  const groups = rankedGroups({...review,excluded});
  if (!groups.some(g=>!g.reason)) return "未能按此条件排名。请核对同场景分组、缺测项及机型，原排名未更改。";
  setRules(review, excluded);
  return (review.rows.some(r=>r.scores.some(s=>s.mock)) ? "演示数据 · " : "") +
    groups.map(g=>g.scene+"："+(g.reason || g.entries.map(e=>e.rank+" "+e.row.device).join("，"))).join("\n\n")+
    "\n\n"+review.change;
}
