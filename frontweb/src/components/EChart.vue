<script setup>
// 通用 ECharts 容器：按需引入 echarts/core，只注册对话结果用到的饼图、柱状图和组件。
// 挂载时初始化，容器尺寸变化时 resize，option 变化时整体替换，卸载时 dispose。
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import * as echarts from 'echarts/core'
import { PieChart, BarChart } from 'echarts/charts'
import { TooltipComponent, LegendComponent, GridComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([PieChart, BarChart, TooltipComponent, LegendComponent, GridComponent, CanvasRenderer])

// 品牌色：藏青与金色交替，深浅拉开，保证相邻扇区可分辨
const PALETTE = ['#122444', '#c9a84c', '#3d5f94', '#e3cb82', '#7189b3', '#8a6b1f', '#a9b8d1', '#5a4a1f']

// jr-glass 主题：画布背景透明（透出玻璃卡片），坐标轴、图例、提示文字统一
// 跟随全局主题文字色（--text / --text-secondary / --muted 的同值字面量），保证在玻璃上可读。
echarts.registerTheme('jr-glass', {
  backgroundColor: 'transparent',
  color: PALETTE,
  textStyle: { color: '#475569' },
  legend: { textStyle: { color: '#475569' } },
  tooltip: {
    backgroundColor: 'rgba(255,255,255,0.96)',
    borderColor: '#e5eaf1',
    textStyle: { color: '#1e293b' },
  },
  categoryAxis: {
    axisLine: { lineStyle: { color: '#cbd5e1' } },
    axisTick: { lineStyle: { color: '#cbd5e1' } },
    axisLabel: { color: '#475569' },
    splitLine: { lineStyle: { color: '#edf1f6' } },
  },
  valueAxis: {
    axisLine: { lineStyle: { color: '#cbd5e1' } },
    axisTick: { lineStyle: { color: '#cbd5e1' } },
    axisLabel: { color: '#475569' },
    splitLine: { lineStyle: { color: '#edf1f6' } },
  },
  pie: { label: { color: '#1e293b' } },
})

const props = defineProps({
  option: { type: Object, required: true },
  height: { type: [Number, String], default: 240 },
})

const el = ref(null)
let chart = null
let observer = null

function render() {
  chart?.setOption({
    color: PALETTE,
    textStyle: { fontFamily: 'Inter, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif' },
    ...props.option,
  }, true)
}

onMounted(() => {
  chart = echarts.init(el.value, 'jr-glass')
  render()
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(el.value)
})

watch(() => props.option, render, { deep: true })

onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div ref="el" class="echart" :style="{ height: typeof height === 'number' ? height + 'px' : height }" />
</template>

<style scoped>
.echart { width: 100%; min-width: 0; }
</style>
