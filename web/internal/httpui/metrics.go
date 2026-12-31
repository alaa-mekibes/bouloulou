package httpui

import (
	"context"
	"fmt"
	"math"
	"strconv"
	"strings"
	"time"
)

type metricsView struct {
	Ready              bool
	Error              string
	CPU                string
	Memory             string
	MemoryPercent      string
	HostDisk           string
	Uptime             string
	CPUPercent         float64
	MemoryPercentValue float64
	DiskPercent        float64
}

func (h *Handler) fetchMetrics(parent context.Context, server serverView) metricsView {
	if server.State != "running" {
		return metricsView{Error: "Start the server to see resource readings."}
	}
	ctx, cancel := context.WithTimeout(parent, 20*time.Second)
	defer cancel()
	response, err := h.broker.CallV2(ctx, "server.metrics", map[string]any{})
	if err != nil {
		return metricsView{Error: describeTransportError(err)}
	}
	if !response.OK {
		return metricsView{Error: brokerErrorInfo(response).message}
	}
	values := response.Result
	cpu, cpuOK := values["cpu_percent"].(string)
	memory, memoryOK := values["memory_usage"].(string)
	memoryPercent, percentOK := values["memory_percent"].(string)
	used, usedOK := values["host_disk_used_bytes"].(float64)
	total, totalOK := values["host_disk_total_bytes"].(float64)
	uptime, uptimeOK := values["uptime_seconds"].(float64)
	if !cpuOK || !memoryOK || !percentOK || !usedOK || !totalOK || !uptimeOK ||
		total <= 0 || used < 0 || used > total || uptime < 0 ||
		math.IsNaN(total) || math.IsNaN(used) || math.IsNaN(uptime) {
		return metricsView{Error: "The server service returned invalid resource readings."}
	}
	minutes := int64(uptime) / 60
	diskPercent := 100 * used / total
	return metricsView{
		Ready: true, CPU: cpu, Memory: memory, MemoryPercent: memoryPercent,
		HostDisk:   fmt.Sprintf("%.0f%% (%s of %s)", diskPercent, formatBytes(used), formatBytes(total)),
		Uptime:     fmt.Sprintf("%dh %dm", minutes/60, minutes%60),
		CPUPercent: parsePercent(cpu), MemoryPercentValue: parsePercent(memoryPercent), DiskPercent: diskPercent,
	}
}

func parsePercent(value string) float64 {
	parsed, err := strconv.ParseFloat(strings.TrimSuffix(strings.TrimSpace(value), "%"), 64)
	if err != nil || math.IsNaN(parsed) || math.IsInf(parsed, 0) || parsed < 0 {
		return 0
	}
	if parsed > 100 {
		return 100
	}
	return parsed
}

func formatBytes(value float64) string {
	if value >= 1024*1024*1024 {
		return fmt.Sprintf("%.1f GiB", value/(1024*1024*1024))
	}
	return fmt.Sprintf("%.1f MiB", value/(1024*1024))
}
