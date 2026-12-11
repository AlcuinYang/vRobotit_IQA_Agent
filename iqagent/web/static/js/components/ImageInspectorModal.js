// Professional IQA Image Inspector Modal:
// - Luma + RGB Histogram & Full-Resolution Pixel Statistics
// - Fit / 100% Original Pixel Zoom
// - Interactive ROI Drag Selection -> One-click Regional IQA Assessment
// - Split Curtain Slider for Pair Image Comparison
import { ref, reactive, computed, watch } from "vue";
import { imageUrl, fetchImageStats } from "../api.js";
import { state, closeImageInspector, applyRegionForAssessment } from "../store.js";

function buildSvgPoints(arr, width = 256, height = 100) {
  if (!Array.isArray(arr) || !arr.length) return "";
  const n = arr.length;
  return arr
    .map((v, i) => {
      const x = ((i / Math.max(1, n - 1)) * width).toFixed(1);
      const y = (height - Math.max(0, Math.min(1, v)) * (height - 6) - 2).toFixed(1);
      return `${x},${y}`;
    })
    .join(" ");
}

function buildAreaPoints(arr, width = 256, height = 100) {
  const line = buildSvgPoints(arr, width, height);
  if (!line) return "";
  return `0,${height} ${line} ${width},${height}`;
}

export default {
  name: "ImageInspectorModal",
  setup() {
    const viewMode = ref("fit"); // "fit" | "zoom100" | "crop" | "split"
    const activeTarget = ref("a"); // "a" | "b" for stats when comparing pair
    const splitPct = ref(50);
    const stats = ref(null);
    const statsLoading = ref(false);

    const imgEl = ref(null);
    const natural = reactive({ w: 0, h: 0 });
    const display = reactive({ w: 0, h: 0 });
    const drag = reactive({ active: false, startX: 0, startY: 0 });
    const roiPx = ref(null); // { x, y, width, height } in original image pixels

    const hasPair = computed(() => Boolean(state.inspector.secondImagePath));
    const hasOverlay = computed(() => Boolean(state.inspector.overlayImagePath));
    const showOverlay = ref(true);
    const currentStatsPath = computed(() =>
      hasPair.value && activeTarget.value === "b"
        ? state.inspector.secondImagePath
        : state.inspector.imagePath
    );
    const stageImagePath = computed(() => {
      if (hasPair.value && activeTarget.value === "b") return state.inspector.secondImagePath;
      if (hasOverlay.value && showOverlay.value) return state.inspector.overlayImagePath;
      return state.inspector.imagePath;
    });

    async function loadStats(path) {
      if (!path) return;
      statsLoading.value = true;
      try {
        stats.value = await fetchImageStats(path);
      } catch {
        stats.value = null;
      } finally {
        statsLoading.value = false;
      }
    }

    watch(
      () => state.inspector.open,
      (isOpen) => {
        if (!isOpen) return;
        activeTarget.value = "a";
        splitPct.value = 50;
        showOverlay.value = Boolean(state.inspector.overlayImagePath && state.inspector.showOverlay);
        if (state.inspector.mode === "split" && hasPair.value) {
          viewMode.value = "split";
        } else if (state.inspector.mode === "crop") {
          viewMode.value = "crop";
        } else {
          viewMode.value = "fit";
        }
        roiPx.value = state.inspector.initialRegion ? { ...state.inspector.initialRegion } : null;
        loadStats(currentStatsPath.value);
      }
    );

    watch(currentStatsPath, (p) => {
      if (state.inspector.open && p) loadStats(p);
    });

    function onImgLoad() {
      const el = imgEl.value;
      if (!el) return;
      natural.w = el.naturalWidth || 1;
      natural.h = el.naturalHeight || 1;
      display.w = el.clientWidth || 1;
      display.h = el.clientHeight || 1;
    }

    function syncDisplaySize() {
      const el = imgEl.value;
      if (!el) return;
      display.w = el.clientWidth || 1;
      display.h = el.clientHeight || 1;
    }

    const roiOverlayStyle = computed(() => {
      if (!roiPx.value || !natural.w || !natural.h) return null;
      syncDisplaySize();
      const sx = display.w / natural.w;
      const sy = display.h / natural.h;
      return {
        left: `${roiPx.value.x * sx}px`,
        top: `${roiPx.value.y * sy}px`,
        width: `${roiPx.value.width * sx}px`,
        height: `${roiPx.value.height * sy}px`,
      };
    });

    function onCropDown(e) {
      if (viewMode.value !== "crop" || !imgEl.value) return;
      syncDisplaySize();
      const rect = imgEl.value.getBoundingClientRect();
      const cx = Math.max(0, Math.min(e.clientX - rect.left, rect.width));
      const cy = Math.max(0, Math.min(e.clientY - rect.top, rect.height));
      drag.active = true;
      drag.startX = cx;
      drag.startY = cy;
    }

    function onCropMove(e) {
      if (!drag.active || !imgEl.value) return;
      const rect = imgEl.value.getBoundingClientRect();
      const cx = Math.max(0, Math.min(e.clientX - rect.left, rect.width));
      const cy = Math.max(0, Math.min(e.clientY - rect.top, rect.height));

      const x0 = Math.min(drag.startX, cx);
      const y0 = Math.min(drag.startY, cy);
      const w = Math.max(4, Math.abs(cx - drag.startX));
      const h = Math.max(4, Math.abs(cy - drag.startY));

      const scaleX = (natural.w || rect.width) / Math.max(1, rect.width);
      const scaleY = (natural.h || rect.height) / Math.max(1, rect.height);

      roiPx.value = {
        x: Math.round(x0 * scaleX),
        y: Math.round(y0 * scaleY),
        width: Math.max(1, Math.round(w * scaleX)),
        height: Math.max(1, Math.round(h * scaleY)),
      };
    }

    function onCropUp() {
      drag.active = false;
    }

    function submitRegion() {
      if (!roiPx.value || !state.inspector.imagePath) return;
      applyRegionForAssessment(state.inspector.imagePath, roiPx.value);
    }

    const histSvg = computed(() => {
      const h = stats.value?.histogram;
      if (!h) return null;
      return {
        lumaArea: buildAreaPoints(h.luma),
        lumaLine: buildSvgPoints(h.luma),
        rLine: buildSvgPoints(h.r),
        gLine: buildSvgPoints(h.g),
        bLine: buildSvgPoints(h.b),
      };
    });

    function shortName(p) {
      return String(p || "").split("/").pop().replace(/^[0-9a-f]{8}-/, "");
    }

    return {
      state,
      viewMode,
      activeTarget,
      splitPct,
      stats,
      statsLoading,
      imgEl,
      roiPx,
      hasPair,
      hasOverlay,
      showOverlay,
      stageImagePath,
      roiOverlayStyle,
      histSvg,
      imageUrl,
      shortName,
      onImgLoad,
      onCropDown,
      onCropMove,
      onCropUp,
      submitRegion,
      closeImageInspector,
    };
  },
  template: `
    <div v-if="state.inspector.open" class="modal-backdrop" @click.self="closeImageInspector">
      <div class="inspector-modal" @mouseup="onCropUp">
        <div class="insp-head">
          <div style="display: flex; align-items: center; gap: 10px; min-width: 0;">
            <strong style="font-size: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">
              {{ hasPair ? (shortName(state.inspector.imagePath) + ' vs ' + shortName(state.inspector.secondImagePath)) : shortName(state.inspector.imagePath) }}
            </strong>
            <span v-if="stats" class="mini-tag mono">{{ stats.resolution }} · {{ stats.format }}</span>
          </div>

          <div class="insp-modes">
            <button
              v-if="hasOverlay && !hasPair"
              class="mode-tab"
              :class="{ active: showOverlay }"
              :title="showOverlay ? '点击隐藏语义遮罩，查看原图' : '点击显示语义遮罩'"
              @click="showOverlay = !showOverlay"
            >
              {{ showOverlay ? '隐藏遮罩' : '显示遮罩' }}
            </button>
            <button v-if="hasPair" class="mode-tab" :class="{ active: viewMode === 'split' }" @click="viewMode = 'split'">
              A/B 滑块对比
            </button>
            <button class="mode-tab" :class="{ active: viewMode === 'fit' }" @click="viewMode = 'fit'">
              适应窗口
            </button>
            <button class="mode-tab" :class="{ active: viewMode === 'zoom100' }" @click="viewMode = 'zoom100'">
              100% 原始像素
            </button>
            <button class="mode-tab" :class="{ active: viewMode === 'crop' }" @click="viewMode = 'crop'">
              框选局部评估
            </button>
            <button class="ghost-btn" title="关闭 (Esc)" @click="closeImageInspector">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
                <path d="M18 6L6 18M6 6l12 12"/>
              </svg>
            </button>
          </div>
        </div>

        <div class="insp-body">
          <!-- Stage -->
          <div class="insp-stage" :class="{ 'zoom-100': viewMode === 'zoom100' }" @mousemove="onCropMove">
            <!-- Split Slider Mode -->
            <div v-if="viewMode === 'split' && hasPair" class="split-stage">
              <img class="split-img-base" :src="imageUrl(state.inspector.secondImagePath)" alt="图B" draggable="false" />
              <img
                class="split-img-top"
                :src="imageUrl(state.inspector.imagePath)"
                alt="图A"
                draggable="false"
                :style="{ clipPath: 'inset(0 ' + (100 - splitPct) + '% 0 0)' }"
              />
              <div class="split-divider" :style="{ left: splitPct + '%' }">
                <div class="split-handle" aria-hidden="true">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M8 7l-5 5 5 5"/><path d="M16 7l5 5-5 5"/>
                  </svg>
                </div>
              </div>
              <span class="split-label left">图 A ({{ splitPct }}%)</span>
              <span class="split-label right">图 B</span>
              <input v-model.number="splitPct" type="range" min="0" max="100" class="split-range" title="拖动滑块对比两图细节" />
            </div>

            <!-- Single / Zoom / ROI Crop Stage -->
            <div v-else class="stage-img-wrap">
              <img
                ref="imgEl"
                class="stage-img"
                :src="imageUrl(stageImagePath)"
                alt=""
                draggable="false"
                @load="onImgLoad"
              />
              <div v-if="roiPx && roiOverlayStyle && viewMode !== 'zoom100'" class="roi-overlay" :style="roiOverlayStyle"></div>
              <div v-if="viewMode === 'crop'" class="crop-hit-area" @mousedown.prevent="onCropDown"></div>
            </div>
          </div>

          <!-- Right Telemetry Panel -->
          <aside class="insp-panel">
            <div v-if="hasPair" style="display: flex; gap: 6px;">
              <button class="mode-tab" style="flex: 1" :class="{ active: activeTarget === 'a' }" @click="activeTarget = 'a'">图 A 指标</button>
              <button class="mode-tab" style="flex: 1" :class="{ active: activeTarget === 'b' }" @click="activeTarget = 'b'">图 B 指标</button>
            </div>

            <!-- ROI Selection Box -->
            <div v-if="viewMode === 'crop' || roiPx" class="roi-action-box">
              <div style="font-size: 12.5px; font-weight: 600; color: var(--accent);">
                局部画质评估选区
              </div>
              <div v-if="roiPx" class="mono" style="font-size: 12px; color: var(--text-secondary);">
                x={{ roiPx.x }}, y={{ roiPx.y }} · {{ roiPx.width }}×{{ roiPx.height }} px
              </div>
              <div v-else style="font-size: 12px; color: var(--muted);">
                在左侧图片上按住鼠标拖拽，框选需要单独评估的局部区域（按原图 100% 无损裁剪评估）。
              </div>
              <div v-if="roiPx" style="display: flex; gap: 6px;">
                <button class="primary-action-btn" @click="submitRegion">评估选中局部区域</button>
                <button class="mode-tab" @click="roiPx = null">清除</button>
              </div>
            </div>

            <!-- RGB + Luma Histogram -->
            <div>
              <div class="insp-sec-title" style="margin-bottom: 8px;">亮度与 RGB 通道分布直方图</div>
              <div class="hist-box">
                <svg v-if="histSvg" class="hist-svg" viewBox="0 0 256 100" preserveAspectRatio="none">
                  <polygon :points="histSvg.lumaArea" fill="rgba(228, 228, 231, 0.22)" />
                  <polyline :points="histSvg.rLine" fill="none" stroke="#fb7185" stroke-width="1.4" opacity="0.85" />
                  <polyline :points="histSvg.gLine" fill="none" stroke="#34d399" stroke-width="1.4" opacity="0.85" />
                  <polyline :points="histSvg.bLine" fill="none" stroke="#60a5fa" stroke-width="1.4" opacity="0.85" />
                  <polyline :points="histSvg.lumaLine" fill="none" stroke="#f4f4f5" stroke-width="1.6" />
                </svg>
                <div v-else style="height: 112px; display: flex; align-items: center; justify-content: center; color: #9ca3af; font-size: 12px;">
                  {{ statsLoading ? '正在计算原图直方图…' : '暂无统计数据' }}
                </div>
                <div class="hist-legend">
                  <span>暗部 (0)</span>
                  <span>白:亮度 · 红/绿/蓝:RGB</span>
                  <span>高光 (255)</span>
                </div>
              </div>
            </div>

            <!-- Full-resolution Objective Stats -->
            <div v-if="stats">
              <div class="insp-sec-title" style="margin-bottom: 8px;">100% 原图客观像素读数</div>
              <div class="stats-grid">
                <div class="stat-cell">
                  <div class="stat-k">平均亮度 / 中位数</div>
                  <div class="stat-v">{{ stats.mean_luma }} / {{ stats.median_luma }}</div>
                </div>
                <div class="stat-cell">
                  <div class="stat-k">动态范围 (P95-P05)</div>
                  <div class="stat-v">{{ stats.dynamic_range_p95_p05 }}</div>
                </div>
                <div class="stat-cell">
                  <div class="stat-k">暗部死黑截断率</div>
                  <div class="stat-v">{{ stats.shadow_clip_pct }}%</div>
                </div>
                <div class="stat-cell">
                  <div class="stat-k">高光过曝截断率</div>
                  <div class="stat-v">{{ stats.highlight_clip_pct }}%</div>
                </div>
                <div class="stat-cell">
                  <div class="stat-k">RMS 对比度</div>
                  <div class="stat-v">{{ stats.rms_contrast }}</div>
                </div>
                <div class="stat-cell">
                  <div class="stat-k">中性灰色温 R-B</div>
                  <div class="stat-v">{{ stats.neutral_warmth_rb > 0 ? ('+' + stats.neutral_warmth_rb) : stats.neutral_warmth_rb }}</div>
                </div>
                <div class="stat-cell">
                  <div class="stat-k">色彩丰富度 (HS)</div>
                  <div class="stat-v">{{ stats.colorfulness_hs }}</div>
                </div>
                <div class="stat-cell">
                  <div class="stat-k">平均饱和度</div>
                  <div class="stat-v">{{ stats.mean_saturation }}</div>
                </div>
              </div>
            </div>
          </aside>
        </div>
      </div>
    </div>
  `,
};
