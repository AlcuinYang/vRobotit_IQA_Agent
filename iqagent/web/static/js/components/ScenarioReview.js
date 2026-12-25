import {computed, ref} from "vue";
import {grades, insufficient, rankedGroups, setRules} from "../review.js";
import {imageUrl} from "../api.js";
import {openImageInspector, saveSessions} from "../store.js";

export default {
  props: { review: Object },
  setup(props) {
    const r = props.review;
    const filter = ref(""), zoom = ref(2), x = ref(50), y = ref(50);
    const groups = computed(() => rankedGroups(r));
    const filtered = computed(() => r.rows.filter(row =>
      !filter.value || (row.manual || row.grade) === filter.value || row.issues.includes(filter.value)));
    const demo = computed(() => r.rows.some(row=>row.scores.some(s=>s.mock)));
    function toggle(key) {
      setRules(r, r.excluded.includes(key) ? r.excluded.filter(k=>k!==key) : [...r.excluded,key]);
      saveSessions();
    }
    function regroup() {
      r.change = "";
      saveSessions();
    }
    function markGroup() {
      r.rows.forEach(row => {if (!row.scene.trim()) row.scene = "同场景";});
      regroup();
    }
    return {grades, insufficient, filtered, filter, groups, zoom, x, y, demo, toggle, regroup, markGroup,
      imageUrl, openImageInspector, saveSessions};
  },
  template: `
    <section class="scenario-review">
      <strong>{{ review.kind === 'screening' ? '批量画质质检 · 整图风险' : '竞品分析 · 同场景对比' }}</strong>
      <span v-if="demo" class="review-demo">含演示分数，仅供验证流程</span>
      <template v-if="review.kind === 'screening'">
        <p>仅检查整图曝光和清晰度，不判断照片去留或主体失焦。缺测或含演示分数时不自动分档。</p>
        <details><summary>查看试用规则</summary>
          <p>两项均达到 80 且曝光方向无异常，标记为未见明显异常。任一低于 40，标记为高风险。其余需复核。阈值未经实拍样本校准。</p>
        </details>
        <label>筛选 <select v-model="filter"><option value="">全部照片</option>
          <option v-for="v in [...grades,insufficient,'曝光','清晰度','缺少指标','演示分数']" :key="v">{{v}}</option>
        </select></label> {{filtered.length}} / {{review.rows.length}} 张
        <div class="screen-list">
          <div v-for="row in filtered" :key="row.path" class="screen-row">
            <button @click="openImageInspector(row.path)" :title="row.name"><img loading="lazy" :src="imageUrl(row.path)" :alt="row.name"></button>
            <div><b>{{row.name}}</b><br>{{row.reason}}<br>
              <span v-for="s in row.scores" :key="s.key">{{s.name}} {{s.score ?? '—'}}　</span></div>
            <select :aria-label="row.name+' 分档'" :value="row.manual || ''"
              @change="row.manual = $event.target.value; saveSessions()">
              <option value="">{{ row.grade }}（自动）</option>
              <option v-for="v in grades" :key="v">{{v}}</option>
            </select>
          </div>
        </div>
        <p>手动标注仅保存在本机会话中，可切回自动结果。原图不变。</p>
      </template>
      <template v-else>
        <details :open="review.rows.some(r=>!r.scene)">
          <summary>核对场景与机型 · {{review.rows.length}} 张</summary>
          <p>按「场景__机型.jpg」分组。未命名的样张请填同一场景名，或确认它们属于同一组。</p>
          <div v-for="row in review.rows" :key="row.path" class="review-fields">
            <span>{{row.name}}</span>
            <input aria-label="场景" placeholder="场景" v-model="row.scene" @change="regroup">
            <input aria-label="机型或版本" placeholder="机型或版本" v-model="row.device" @change="regroup">
          </div>
          <button v-if="review.rows.every(r=>!r.scene)" @click="markGroup">确认全部为同一场景</button>
        </details>
        <p>勾选计分项，按组内共同可用的同源分数等权排序。未接入独立噪声与细节保留评价。</p>
        <label v-for="m in review.metrics" :key="m.key"><input type="checkbox" :checked="!review.excluded.includes(m.key)" @change="toggle(m.key)"> {{m.name}}　</label>
        <p aria-live="polite" v-if="review.change">{{review.change}}</p>
        <div v-for="g in groups" :key="g.scene" class="review-group">
          <b>{{g.scene || '未分组'}}</b> · {{g.reason || '计分：'+ review.metrics.filter(m=>g.keys.includes(m.key)).map(m=>m.name).join('、')}}
          <div class="review-scroll"><table><thead><tr><th>名次</th><th>机型 / 版本</th><th v-for="m in review.metrics" :key="m.key">{{m.name}}</th><th>均分</th></tr></thead>
          <tbody><tr v-for="e in g.entries" :key="e.row.path"><td>{{e.rank ?? '—'}}</td><td>{{e.row.device}}</td>
            <td v-for="m in review.metrics" :key="m.key"><button @click="openImageInspector(e.row.path)" :title="e.row.name">{{e.row.scores.find(s=>s.key===m.key)?.score ?? '缺测'}}</button></td>
            <td>{{e.mean?.toFixed(1) ?? '—'}}</td></tr></tbody></table></div>
          <details v-if="g.scene && g.rows.length>1">
            <summary>局部并排复核 · 同比例位置，未自动配准</summary>
            <label>放大 <input type="range" min="1" max="6" v-model="zoom"></label>
            <label>横向 <input type="range" v-model="x"></label>
            <label>纵向 <input type="range" v-model="y"></label>
            <div class="review-tiles"><div v-for="row in g.rows" :key="row.path">{{row.device}}
              <button @click="openImageInspector(row.path)"><img loading="lazy" :src="imageUrl(row.path)" :alt="row.name"
               :style="{transform:'scale('+zoom+')', transformOrigin:x+'% '+y+'%'}"></button>
            </div></div>
          </details>
        </div>
      </template>
    </section>`
};
