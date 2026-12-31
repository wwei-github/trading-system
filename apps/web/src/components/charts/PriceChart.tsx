/** K 线图：ECharts 蜡烛图 + 均线/通道图层 + 十字线联动 + 缩放。 */
import * as React from "react";
import ReactECharts from "echarts-for-react";
import type { EChartsOption } from "echarts";

export interface BarPoint {
  close_at: string;
  open: string;
  high: string;
  low: string;
  close: string;
  volume?: string;
  is_final?: boolean;
}

export interface Overlay {
  name: string;
  color: string;
  points: (number | null)[];
}

export function PriceChart({
  bars,
  overlays = [],
  height = 360,
  onCrosshair,
  markers = [],
  timezone,
}: {
  bars: BarPoint[];
  overlays?: Overlay[];
  height?: number;
  onCrosshair?: (index: number) => void;
  markers?: { index: number; label: string; color: string }[];
  timezone?: string;
}) {
  const option = React.useMemo<EChartsOption>(() => {
    const times = bars.map((b) => {
      const d = new Date(b.close_at);
      return Number.isNaN(d.getTime()) ? b.close_at : d.toISOString().slice(0, 16).replace("T", " ");
    });
    const ohlc = bars.map((b) => [Number(b.open), Number(b.close), Number(b.low), Number(b.high)]);
    const series: any[] = [
      {
        name: "K线",
        type: "candlestick",
        data: ohlc,
        itemStyle: { color: "#ef4444", color0: "#22c55e", borderColor: "#ef4444", borderColor0: "#22c55e" },
      },
      ...overlays.map((o) => ({
        name: o.name,
        type: "line",
        data: o.points,
        showSymbol: false,
        lineStyle: { width: 1, color: o.color },
        itemStyle: { color: o.color },
      })),
      ...markers.map((m) => ({
        name: m.label,
        type: "scatter",
        data: [[m.index, Number(bars[m.index]?.low ?? 0) * 0.98]],
        symbolSize: 8,
        itemStyle: { color: m.color },
        tooltip: { formatter: () => m.label },
      })),
    ];
    return {
      animation: false,
      backgroundColor: "transparent",
      grid: { left: 60, right: 16, top: 24, bottom: 48 },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        formatter: (params: any) => {
          const p = Array.isArray(params) ? params[0] : params;
          const b = bars[p.dataIndex];
          if (!b) return "";
          return `${times[p.dataIndex]}<br/>开 ${b.open} 高 ${b.high} 低 ${b.low} 收 ${b.close}`;
        },
      },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      xAxis: { type: "category", data: times, boundaryGap: true, axisLabel: { fontSize: 10 } },
      yAxis: { type: "value", scale: true, axisLabel: { fontSize: 10 } },
      dataZoom: [
        { type: "inside", start: Math.max(0, 100 - (120 / Math.max(1, bars.length)) * 100), end: 100 },
        { type: "slider", height: 18, bottom: 8 },
      ],
      series,
    };
  }, [bars, overlays, markers]);

  return (
    <ReactECharts
      option={option}
      style={{ height, width: "100%" }}
      notMerge
      onEvents={{
        updateAxisPointer: (e: any) => {
          const idx = e?.axesInfo?.[0]?.value;
          if (typeof idx === "number") onCrosshair?.(idx);
        },
      }}
    />
  );
}

export function EquityChart({ points, height = 220 }: { points: { t: string; equity: string }[]; height?: number }) {
  const option = React.useMemo<EChartsOption>(() => ({
    animation: false,
    grid: { left: 60, right: 16, top: 16, bottom: 32 },
    tooltip: { trigger: "axis" },
    xAxis: { type: "category", data: points.map((p) => p.t.slice(0, 10)), axisLabel: { fontSize: 10 } },
    yAxis: { type: "value", scale: true, axisLabel: { fontSize: 10 } },
    series: [{ type: "line", data: points.map((p) => Number(p.equity)), showSymbol: false, lineStyle: { width: 1.5, color: "#3b82f6" } }],
  }), [points]);
  return <ReactECharts option={option} style={{ height, width: "100%" }} notMerge />;
}
