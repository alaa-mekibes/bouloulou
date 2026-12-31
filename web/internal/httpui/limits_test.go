package httpui

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"

	"bouloulou/web/internal/broker"
)

type slowEventWriter struct {
	header   http.Header
	writes   int
	deadline time.Time
}

func (w *slowEventWriter) Header() http.Header {
	if w.header == nil {
		w.header = make(http.Header)
	}
	return w.header
}
func (w *slowEventWriter) WriteHeader(int) {}
func (w *slowEventWriter) Write(data []byte) (int, error) {
	w.writes++
	if w.writes > 1 {
		return 0, context.DeadlineExceeded
	}
	return len(data), nil
}
func (w *slowEventWriter) Flush() {}
func (w *slowEventWriter) SetWriteDeadline(deadline time.Time) error {
	w.deadline = deadline
	return nil
}

func TestLiveEventsReleaseSlowClient(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(func(string) (broker.Response, error) {
		return okResult(map[string]any{"cursor": "1", "lines": []any{"message"}}), nil
	})
	writer := &slowEventWriter{}
	req := httptest.NewRequest(http.MethodGet, "/events", nil)
	req.AddCookie(e.login())
	e.handler.ServeHTTP(writer, req)
	if writer.writes != 2 || writer.deadline.IsZero() {
		t.Fatalf("slow writer: %d writes, deadline %v", writer.writes, writer.deadline)
	}
	h := e.handler.(*Handler)
	h.streamMu.Lock()
	active := h.activeStreams
	h.streamMu.Unlock()
	if active != 0 {
		t.Fatalf("slow client held %d stream slots", active)
	}
}

func TestAdministrativeCommandsHaveBoundedRate(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	session := e.login()
	csrf := e.csrfFor(session)
	e.broker.resetCalls()
	for i := 0; i < 10; i++ {
		got := e.post("/console", url.Values{"command": {"list"}, "csrf_token": {csrf}}, session)
		if got.Code != http.StatusOK {
			t.Fatalf("command %d returned %d", i+1, got.Code)
		}
	}
	got := e.post("/players/kick", url.Values{"name": {"Alex"}, "confirm": {"yes"}, "csrf_token": {csrf}}, session)
	if got.Code != http.StatusTooManyRequests {
		t.Fatalf("11th administrative command returned %d", got.Code)
	}
	for _, action := range e.broker.callList() {
		if action == "players.kick" {
			t.Fatal("rate-limited action reached the broker")
		}
	}
}

func TestLiveEventsCapAndStop(t *testing.T) {
	e := newTestEnv(t)
	session := e.login()
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return okResult(map[string]any{"cursor": "0", "lines": []any{}}), nil
	})
	start := func() (context.CancelFunc, <-chan struct{}) {
		ctx, cancel := context.WithCancel(context.Background())
		req := httptest.NewRequest(http.MethodGet, "/events", nil).WithContext(ctx)
		req.AddCookie(session)
		done := make(chan struct{})
		go func() {
			e.handler.ServeHTTP(httptest.NewRecorder(), req)
			close(done)
		}()
		return cancel, done
	}
	cancel1, done1 := start()
	defer cancel1()
	cancel2, done2 := start()
	defer cancel2()
	deadline := time.Now().Add(time.Second)
	for {
		h := e.handler.(*Handler)
		h.streamMu.Lock()
		active := h.activeStreams
		h.streamMu.Unlock()
		if active == 2 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("two streams did not open")
		}
		select {
		case <-done1:
			t.Fatal("first stream ended early")
		case <-done2:
			t.Fatal("second stream ended early")
		default:
		}
	}
	if got := e.get("/events", session); got.Code != http.StatusTooManyRequests {
		t.Fatalf("third stream returned %d", got.Code)
	}
	cancel1()
	cancel2()
	select {
	case <-done1:
	case <-time.After(time.Second):
		t.Fatal("first stream did not stop")
	}
	select {
	case <-done2:
	case <-time.After(time.Second):
		t.Fatal("second stream did not stop")
	}
}

func TestLiveEventsReportStoppedServer(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return errorResult("unavailable", "Minecraft server is not running."), nil
	})
	got := e.get("/events", e.login())
	if got.Code != http.StatusOK || !strings.Contains(got.Body.String(), "event: status\n") {
		t.Fatalf("missing stopped-server event: %d %s", got.Code, got.Body.String())
	}
}

func TestLiveMonitoringEmitsRealMetricsOnlyToAuthenticatedUsers(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		if action != "server.metrics" {
			t.Fatalf("monitoring requested %q", action)
		}
		return okResult(map[string]any{
			"cpu_percent": "2.50%", "memory_usage": "1GiB / 2GiB",
			"memory_percent": "50.00%", "host_disk_used_bytes": float64(1024),
			"host_disk_total_bytes": float64(2048), "uptime_seconds": float64(120),
		}), nil
	})
	if got := e.get("/events?topic=metrics"); got.Code != http.StatusSeeOther {
		t.Fatalf("unauthenticated monitoring returned %d", got.Code)
	}
	ctx, cancel := context.WithCancel(context.Background())
	req := httptest.NewRequest(http.MethodGet, "/events?topic=metrics", nil).WithContext(ctx)
	req.AddCookie(e.login())
	recorder := httptest.NewRecorder()
	done := make(chan struct{})
	go func() {
		e.handler.ServeHTTP(recorder, req)
		close(done)
	}()
	select {
	case <-done:
		t.Fatal("monitoring stream exited before cancellation")
	case <-time.After(50 * time.Millisecond):
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("monitoring stream did not cancel")
	}
	if got := recorder.Body.String(); !strings.Contains(got, "event: metrics\n") ||
		!strings.Contains(got, `\"cpu\":\"2.50%\"`) {
		t.Fatalf("missing sourced metrics: %s", got)
	}
}

func TestServerPageExposesLiveMetricTargets(t *testing.T) {
	e := newTestEnv(t)
	e.broker.setStatus(true, true)
	e.broker.setOperation(func(action string) (broker.Response, error) {
		return okResult(map[string]any{
			"cpu_percent": "2.50%", "memory_usage": "1GiB / 2GiB",
			"memory_percent": "50.00%", "host_disk_used_bytes": float64(1024),
			"host_disk_total_bytes": float64(2048), "uptime_seconds": float64(120),
		}), nil
	})
	got := e.get("/", e.login())
	if got.Code != http.StatusOK {
		t.Fatalf("server page status: %d", got.Code)
	}
	for _, field := range []string{"cpu", "memory", "memory_percent", "host_disk", "uptime"} {
		if !strings.Contains(got.Body.String(), `data-live-metric="`+field+`"`) {
			t.Errorf("missing live target %s", field)
		}
	}
	if !strings.Contains(got.Body.String(), `data-monitor-state`) {
		t.Error("missing visible monitoring connection state")
	}
}
