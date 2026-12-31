package broker

import (
	"bufio"
	"context"
	"encoding/json"
	"net"
	"path/filepath"
	"testing"
	"time"
)

func fakeBroker(t *testing.T, reply func(net.Conn)) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "broker.sock")
	listener, err := net.Listen("unix", path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { listener.Close() })
	go func() {
		conn, err := listener.Accept()
		if err == nil {
			defer conn.Close()
			reply(conn)
		}
	}()
	return path
}

func TestClientRejectsMismatchAndTimeout(t *testing.T) {
	t.Run("version mismatch", func(t *testing.T) {
		path := fakeBroker(t, func(conn net.Conn) {
			bufio.NewReader(conn).ReadBytes('\n')
			conn.Write([]byte(`{"version":2,"ok":true,"result":{}}` + "\n"))
		})
		_, err := New(path).Call(context.Background(), "server.status", map[string]any{})
		if err == nil {
			t.Fatal("accepted incompatible broker response")
		}
	})
	t.Run("read deadline", func(t *testing.T) {
		path := fakeBroker(t, func(conn net.Conn) {
			bufio.NewReader(conn).ReadBytes('\n')
			time.Sleep(150 * time.Millisecond)
		})
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Millisecond)
		defer cancel()
		started := time.Now()
		_, err := New(path).Call(ctx, "server.status", map[string]any{})
		if err == nil || time.Since(started) > 140*time.Millisecond {
			t.Fatalf("read ignored deadline: %v", err)
		}
	})
}

func TestClientSendsBoundedVersionedRequest(t *testing.T) {
	path := fakeBroker(t, func(conn net.Conn) {
		line, _ := bufio.NewReader(conn).ReadBytes('\n')
		var request map[string]any
		json.Unmarshal(line, &request)
		if request["version"] != float64(1) || request["action"] != "server.status" {
			t.Errorf("unexpected request: %s", line)
		}
		conn.Write([]byte(`{"version":1,"ok":true,"result":{"installed":false,"running":false}}` + "\n"))
	})
	response, err := New(path).Call(context.Background(), "server.status", map[string]any{})
	if err != nil || !response.OK || response.Result["installed"] != false {
		t.Fatalf("unexpected response: %+v, %v", response, err)
	}
	_, err = New(path).Call(context.Background(), "server.status", map[string]any{"payload": string(make([]byte, 16384))})
	if err == nil {
		t.Fatal("sent oversized request")
	}
}

func TestClientV2RequiresMatchingReply(t *testing.T) {
	path := fakeBroker(t, func(conn net.Conn) {
		line, _ := bufio.NewReader(conn).ReadBytes('\n')
		var request map[string]any
		json.Unmarshal(line, &request)
		if request["version"] != float64(2) || request["action"] != "console.execute_rcon" {
			t.Errorf("unexpected v2 request: %s", line)
		}
		conn.Write([]byte(`{"version":2,"ok":true,"result":{"output":"No players online"}}` + "\n"))
	})
	reply, err := New(path).CallV2(context.Background(), "console.execute_rcon", map[string]any{"command": "list"})
	if err != nil || !reply.OK || reply.Result["output"] != "No players online" {
		t.Fatalf("unexpected v2 reply: %+v, %v", reply, err)
	}
}

func TestClientV3RequiresMatchingReply(t *testing.T) {
	path := fakeBroker(t, func(conn net.Conn) {
		line, _ := bufio.NewReader(conn).ReadBytes('\n')
		var request map[string]any
		json.Unmarshal(line, &request)
		if request["version"] != float64(3) || request["action"] != "backup.list" {
			t.Errorf("unexpected v3 request: %s", line)
		}
		conn.Write([]byte(`{"version":3,"ok":true,"result":{"backups":[]}}` + "\n"))
	})
	reply, err := New(path).CallV3(context.Background(), "backup.list", nil)
	if err != nil || !reply.OK {
		t.Fatalf("unexpected v3 reply: %+v, %v", reply, err)
	}
}

func TestClientCallV4UsesVersionFour(t *testing.T) {
	path := fakeBroker(t, func(conn net.Conn) {
		bufio.NewReader(conn).ReadBytes('\n')
		conn.Write([]byte(`{"version":4,"ok":true,"result":{"installed":true}}` + "\n"))
	})
	reply, err := New(path).CallV4(context.Background(), "bot.status", nil)
	if err != nil || !reply.OK {
		t.Fatalf("unexpected v4 reply: %+v, %v", reply, err)
	}
}

func TestClientRejectsUnboundedOrMalformedResponse(t *testing.T) {
	for _, body := range []string{
		`{"version":1,"ok":null,"error":{"code":"busy","message":"Busy"}}` + "\n",
		`{"version":1,"ok":true,"result":{},"extra":{}}` + "\n",
		`{"version":2,"version":1,"ok":true,"result":{}}` + "\n",
		`{"version":1,"ok":false,"error":{"code":"busy","code":"timeout","message":"Busy"}}` + "\n",
		string(make([]byte, 128*1024+1)) + "\n",
	} {
		path := fakeBroker(t, func(conn net.Conn) {
			bufio.NewReader(conn).ReadBytes('\n')
			conn.Write([]byte(body))
		})
		if _, err := New(path).Call(context.Background(), "server.status", nil); err == nil {
			t.Fatalf("accepted invalid response: length %d", len(body))
		}
	}
}

func TestClientCallV5UsesVersionFive(t *testing.T) {
	path := fakeBroker(t, func(conn net.Conn) {
		line, _ := bufio.NewReader(conn).ReadBytes('\n')
		var request map[string]any
		json.Unmarshal(line, &request)
		if request["version"] != float64(5) || request["action"] != "bouloulou.update_availability" {
			t.Errorf("unexpected v5 request: %s", line)
		}
		conn.Write([]byte(`{"version":5,"ok":true,"result":{"status":"unknown"}}` + "\n"))
	})
	reply, err := New(path).CallV5(context.Background(), "bouloulou.update_availability", nil)
	if err != nil || !reply.OK || reply.Result["status"] != "unknown" {
		t.Fatalf("CallV5 = %#v, %v", reply, err)
	}
}
