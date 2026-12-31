package broker

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"time"
)

const maxRequest = 16 * 1024
const maxResponse = 128 * 1024
const maxBrokerWait = 35 * time.Minute

type Client struct {
	Path string
}

func New(path string) *Client {
	return &Client{Path: path}
}

type Error struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type Response struct {
	Version int            `json:"version"`
	OK      bool           `json:"ok"`
	Result  map[string]any `json:"result,omitempty"`
	Error   *Error         `json:"error,omitempty"`
}

// rejectDuplicateKeys fails closed on repeated JSON object keys. encoding/json
// silently keeps the last occurrence, so a reply such as
// {"version":2,"version":1,...} would otherwise pass the version check.
func rejectDuplicateKeys(data []byte) error {
	return checkUniqueKeys(json.NewDecoder(bytes.NewReader(data)))
}

func checkUniqueKeys(dec *json.Decoder) error {
	token, err := dec.Token()
	if err != nil {
		return err
	}
	delim, isDelim := token.(json.Delim)
	if !isDelim {
		return nil
	}
	switch delim {
	case '{':
		seen := make(map[string]bool)
		for dec.More() {
			keyToken, err := dec.Token()
			if err != nil {
				return err
			}
			key, ok := keyToken.(string)
			if !ok {
				return errors.New("invalid broker response object key")
			}
			if seen[key] {
				return fmt.Errorf("duplicate broker response key %q", key)
			}
			seen[key] = true
			if err := checkUniqueKeys(dec); err != nil {
				return err
			}
		}
		_, err = dec.Token()
		return err
	case '[':
		for dec.More() {
			if err := checkUniqueKeys(dec); err != nil {
				return err
			}
		}
		_, err = dec.Token()
		return err
	}
	return nil
}

func (c *Client) Call(ctx context.Context, action string, args any) (Response, error) {
	return c.callVersion(ctx, 1, action, args)
}

func (c *Client) CallV2(ctx context.Context, action string, args any) (Response, error) {
	return c.callVersion(ctx, 2, action, args)
}

func (c *Client) CallV3(ctx context.Context, action string, args any) (Response, error) {
	return c.callVersion(ctx, 3, action, args)
}

func (c *Client) CallV4(ctx context.Context, action string, args any) (Response, error) {
	return c.callVersion(ctx, 4, action, args)
}

func (c *Client) CallV5(ctx context.Context, action string, args any) (Response, error) {
	return c.callVersion(ctx, 5, action, args)
}

func (c *Client) callVersion(ctx context.Context, version int, action string, args any) (Response, error) {
	var response Response
	if args == nil {
		args = map[string]any{}
	}
	request, err := json.Marshal(struct {
		Version int    `json:"version"`
		Action  string `json:"action"`
		Args    any    `json:"args"`
	}{version, action, args})
	if err != nil {
		return response, err
	}
	if len(request)+1 > maxRequest {
		return response, errors.New("broker request exceeds size limit")
	}
	dialer := &net.Dialer{}
	conn, err := dialer.DialContext(ctx, "unix", c.Path)
	if err != nil {
		return response, err
	}
	defer conn.Close()
	deadline := time.Now().Add(maxBrokerWait)
	if limit, ok := ctx.Deadline(); ok && limit.Before(deadline) {
		deadline = limit
	}
	if err = conn.SetDeadline(deadline); err != nil {
		return response, err
	}
	stop := context.AfterFunc(ctx, func() { conn.SetDeadline(time.Now()) })
	defer stop()
	writer := bufio.NewWriter(conn)
	if _, err = writer.Write(append(request, '\n')); err != nil {
		return response, err
	}
	if err = writer.Flush(); err != nil {
		return response, err
	}
	line, err := bufio.NewReader(io.LimitReader(conn, maxResponse+1)).ReadBytes('\n')
	if err != nil {
		return response, err
	}
	if len(line) > maxResponse {
		return response, errors.New("broker response exceeds size limit")
	}
	if err = rejectDuplicateKeys(line); err != nil {
		return response, err
	}
	var envelope map[string]json.RawMessage
	if err = json.Unmarshal(line, &envelope); err != nil {
		return response, err
	}
	if len(envelope) != 3 {
		return response, errors.New("invalid broker response fields")
	}
	var ok bool
	if string(envelope["ok"]) != "true" && string(envelope["ok"]) != "false" {
		return response, errors.New("invalid broker success flag")
	}
	if err = json.Unmarshal(envelope["ok"], &ok); err != nil {
		return response, err
	}
	if err = json.Unmarshal(line, &response); err != nil {
		return response, err
	}
	if response.Version != version {
		return response, fmt.Errorf("incompatible broker protocol version: %d", response.Version)
	}
	if ok {
		if _, present := envelope["result"]; !present || response.Result == nil {
			return response, errors.New("missing broker result")
		}
	} else if _, present := envelope["error"]; !present || response.Error == nil ||
		response.Error.Code == "" || response.Error.Message == "" {
		return response, errors.New("missing broker error")
	}
	return response, nil
}
