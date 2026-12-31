package httpui

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strconv"
	"time"
)

const maxLiveStreams = 2

func (h *Handler) handleEvents(w http.ResponseWriter, r *http.Request) {
	if _, _, ok := h.requireAuth(w, r); !ok {
		return
	}
	topic := r.URL.Query().Get("topic")
	if topic != "" && topic != "metrics" {
		http.Error(w, "Unknown live stream.", http.StatusBadRequest)
		return
	}
	h.streamMu.Lock()
	if h.activeStreams >= maxLiveStreams {
		h.streamMu.Unlock()
		http.Error(w, "Too many live log connections. Close another tab and retry.", http.StatusTooManyRequests)
		return
	}
	h.activeStreams++
	h.streamMu.Unlock()
	defer func() {
		h.streamMu.Lock()
		h.activeStreams--
		h.streamMu.Unlock()
	}()

	w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Accel-Buffering", "no")
	controller := http.NewResponseController(w)
	if err := controller.SetWriteDeadline(time.Now().Add(5 * time.Second)); err != nil && !errors.Is(err, http.ErrNotSupported) {
		return
	}
	if _, err := fmt.Fprint(w, ": connected\n\n"); err != nil {
		return
	}
	if err := controller.Flush(); err != nil {
		return
	}
	cursor := time.Now().UnixNano()
	offset := 0
	ticker := time.NewTicker(3 * time.Second)
	defer ticker.Stop()
	for {
		if _, _, ok := h.authenticate(r); !ok {
			return
		}
		if topic == "metrics" {
			metrics := h.fetchMetrics(r.Context(), serverView{State: "running"})
			if !metrics.Ready {
				_ = sendEvent(controller, w, "status", "Live monitoring is unavailable. Reload after the server starts.")
				return
			}
			payload, _ := json.Marshal(map[string]any{
				"cpu": metrics.CPU, "memory": metrics.Memory,
				"memory_percent": metrics.MemoryPercent, "host_disk": metrics.HostDisk,
				"uptime":      metrics.Uptime,
				"cpu_percent": metrics.CPUPercent, "memory_percent_value": metrics.MemoryPercentValue,
				"disk_percent": metrics.DiskPercent,
			})
			if sendEvent(controller, w, "metrics", string(payload)) != nil {
				return
			}
			select {
			case <-r.Context().Done():
				return
			case <-ticker.C:
			}
			continue
		}
		ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
		response, err := h.broker.CallV2(ctx, "server.logs_stream", map[string]any{
			"since": strconv.FormatInt(cursor, 10),
			"skip":  offset,
		})
		cancel()
		if r.Context().Err() != nil {
			return
		}
		if err != nil || !response.OK {
			_ = sendEvent(controller, w, "status", "Live logs are unavailable. Reload after the server starts.")
			return
		}
		next, ok := response.Result["cursor"].(string)
		position, parseErr := strconv.ParseInt(next, 10, 64)
		lines, linesErr := parseLogLines(response.Result["lines"])
		nextOffset := 0
		if raw, exists := response.Result["offset"]; exists {
			value, valid := raw.(float64)
			if !valid || value < 0 || value > 100 || value != float64(int(value)) {
				_ = sendEvent(controller, w, "status", "Live logs returned invalid data.")
				return
			}
			nextOffset = int(value)
		}
		if !ok || parseErr != nil || linesErr != nil || position < 0 || len(lines) > 100 {
			_ = sendEvent(controller, w, "status", "Live logs returned invalid data.")
			return
		}
		if position > cursor {
			cursor = position
			offset = nextOffset
		} else if position == cursor {
			offset = nextOffset
		}
		for _, line := range lines {
			if len(line) > 65536 || sendEvent(controller, w, "log", line) != nil {
				return
			}
		}
		select {
		case <-r.Context().Done():
			return
		case <-ticker.C:
		}
	}
}

func sendEvent(controller *http.ResponseController, w http.ResponseWriter, kind, value string) error {
	if err := controller.SetWriteDeadline(time.Now().Add(5 * time.Second)); err != nil && !errors.Is(err, http.ErrNotSupported) {
		return err
	}
	if _, err := fmt.Fprintf(w, "event: %s\ndata: %s\n\n", kind, strconv.Quote(value)); err != nil {
		return err
	}
	return controller.Flush()
}
