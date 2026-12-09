// 评估记录列表（F16）：点一行打开渲染好的评估详情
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
            <h2>评估记录</h2>
            <p>以往每次评估的结果和报告，点开一条查看详情</p>
          </div>
          <button class="top-chip" @click="refreshRuns">
            <span>{{ state.runsLoading ? '刷新中…' : '刷新记录' }}</span>
          </button>
        </div>

        <div class="runs-table-card">
          <div class="runs-row head">
            <span>评估时间</span>
            <span class="hide-sm">类型</span>
            <span>图片</span>
            <span>整体得分</span>
            <span class="hide-sm">报告</span>
          </div>

          <div v-if="!state.runs.length" class="runs-empty">
            暂无评估记录。在对话里评估一张图片后，这里会出现一条记录。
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
            <span class="hide-sm">
              <span v-if="r.warnings_count > 0" class="mini-tag warn">有报告 · {{ r.warnings_count }} 处留意</span>
              <span v-else-if="r.has_synthesis" class="mini-tag ok">有报告</span>
              <span v-else class="mini-tag">仅评分</span>
            </span>
          </div>
        </div>
      </div>
    </main>
  `,
};
