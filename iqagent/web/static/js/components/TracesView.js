// F16 Process Inspection History View
import { state, refreshRuns, openTraceDrawer } from "../store.js";

const TASK_LABELS = {
  single: "单图评价",
  region: "局部评价",
  pair: "双图对比",
};

export default {
  name: "TracesView",
  setup() {
    function formatTime(iso) {
      return String(iso || "").replace("T", " ");
    }

    function cleanTarget(r) {
      const a = String(r.image_name || "").replace(/^[0-9a-f]{8}-/, "");
      if (r.second_image_name) {
        const b = String(r.second_image_name).replace(/^[0-9a-f]{8}-/, "");
        return `${a} vs ${b}`;
      }
      return a;
    }

    return {
      state,
      TASK_LABELS,
      refreshRuns,
      openTraceDrawer,
      formatTime,
      cleanTarget,
    };
  },
  template: `
    <main class="view-pane scroll-view">
      <div class="page-wrap">
        <div class="page-head">
          <div>
            <h2>过程回看（F16 / F17）</h2>
            <p>面向实验室成员排查：查看每次评估的模型原始输出、定义/规程/实现版本号、大脑合成报告及一致性核查</p>
          </div>
          <button class="top-chip" @click="refreshRuns">
            <span>{{ state.runsLoading ? '刷新中…' : '刷新记录' }}</span>
          </button>
        </div>

        <div class="runs-table-card">
          <div class="runs-row head">
            <span>评估时间</span>
            <span class="hide-sm">任务形式</span>
            <span>评估对象</span>
            <span>整体得分</span>
            <span class="hide-sm">调用实现</span>
            <span>报告核查</span>
          </div>

          <div v-if="!state.runs.length" class="runs-empty">
            暂无评估记录。在对话中评估一张图片后即可在此回看完整内部过程。
          </div>

          <div
            v-for="r in state.runs"
            :key="r.id"
            class="runs-row"
            @click="openTraceDrawer(r.id)"
          >
            <span class="mono" style="font-size: 12px; color: var(--muted);">{{ formatTime(r.created_at) }}</span>
            <span class="hide-sm"><span class="mini-tag">{{ TASK_LABELS[r.task] || r.task }}</span></span>
            <span class="runs-file" :title="r.image_path">{{ cleanTarget(r) }}</span>
            <span class="mono" style="font-weight: 600;">
              {{ r.overall_score != null ? (r.overall_score + ' / 100') : (r.capability_count + ' 项') }}
            </span>
            <span class="hide-sm" style="font-size: 12px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
              {{ (r.implementations || []).join(', ') || '—' }}
            </span>
            <span>
              <span v-if="r.warnings_count > 0" class="mini-tag warn">⚠ {{ r.warnings_count }} 提示</span>
              <span v-else-if="r.has_synthesis" class="mini-tag ok">已核查</span>
              <span v-else class="mini-tag">仅工具输出</span>
            </span>
          </div>
        </div>
      </div>
    </main>
  `,
};
