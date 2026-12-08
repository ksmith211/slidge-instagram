// Instagram protocol adapter for slidge-instagram, licensed under AGPL-3.0-or-later.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"github.com/rs/zerolog"
	"go.mau.fi/mautrix-meta/pkg/instameow"
	"go.mau.fi/mautrix-meta/pkg/instameow/slidetypes"
	"go.mau.fi/mautrix-meta/pkg/messagix/cookies"
	"go.mau.fi/mautrix-meta/pkg/messagix/httpclient"
	"go.mau.fi/mautrix-meta/pkg/messagix/types"
)

// Each process owns one login. Requests and responses are JSON lines on private
// pipes; stdout must never contain logs, and credentials must never go on argv.
type request struct {
	ID     json.RawMessage `json:"id"`
	Method string          `json:"method"`
	Params json.RawMessage `json:"params"`
}

type response struct {
	ID     json.RawMessage `json:"id"`
	Result any             `json:"result,omitempty"`
	Error  string          `json:"error,omitempty"`
}

type backend struct {
	mu            sync.Mutex
	client        *instameow.Client
	loginClient   *instameow.Client
	loginDevice   *types.InstagramLoginDevice
	nativeSession *types.InstagramNativeSession
	emit          func(any) error
	connected     bool
	ackCounter    atomic.Uint64
	acks          sync.Map
}

func (b *backend) call(ctx context.Context, method string, params json.RawMessage) (any, error) {
	if method == "ack_event" {
		var req struct {
			EventID uint64 `json:"event_id"`
		}
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		value, ok := b.acks.LoadAndDelete(req.EventID)
		if !ok {
			return nil, errors.New("unknown or expired event acknowledgement")
		}
		close(value.(chan struct{}))
		return map[string]bool{"acknowledged": true}, nil
	}
	if method == "get_login_device" {
		b.mu.Lock()
		defer b.mu.Unlock()
		return map[string]any{"device": b.loginDevice}, nil
	}
	if method == "cancel_native_login" {
		if b.loginClient != nil {
			b.loginClient.ClearInstagramCAALoginState()
			b.loginClient = nil
		}
		return map[string]bool{"cancelled": true}, nil
	}
	if method == "restore_session" {
		var saved struct {
			Cookies map[cookies.MetaCookieName]string `json:"cookies"`
			Native  *types.InstagramNativeSession     `json:"native_session"`
			Device  *types.InstagramLoginDevice       `json:"device"`
		}
		if err := json.Unmarshal(params, &saved); err != nil {
			return nil, err
		}
		jar := &cookies.Cookies{Platform: types.Instagram}
		jar.UpdateValues(saved.Cookies)
		if missing := jar.GetMissingCookieNames(); len(missing) > 0 {
			return nil, fmt.Errorf("missing required cookies: %v", missing)
		}
		client := b.newClient(jar, saved.Native)
		viewer, mailbox, err := client.LoadIndex(ctx)
		if err != nil {
			return nil, fmt.Errorf("Instagram session restore failed: %w", err)
		}
		if b.client != nil {
			b.client.Disconnect()
		}
		b.client, b.connected = client, false
		b.mu.Lock()
		b.nativeSession, b.loginDevice = saved.Native, saved.Device
		b.mu.Unlock()
		return map[string]any{"viewer": viewer, "mailbox": mailbox}, nil
	}
	if method == "start_native_login" {
		var options struct {
			Device *types.InstagramLoginDevice `json:"device"`
		}
		if err := json.Unmarshal(params, &options); err != nil {
			return nil, err
		}
		jar := &cookies.Cookies{Platform: types.Instagram}
		jar.UpdateValues(nil)
		b.mu.Lock()
		b.loginDevice = options.Device
		b.mu.Unlock()
		b.loginClient = instameow.NewClient(instameow.ClientParams{
			Cookies: jar, Log: zerolog.Nop(), MobileLoginDevice: options.Device,
			SaveMobileLoginDevice: func(_ context.Context, device types.InstagramLoginDevice) error {
				b.mu.Lock()
				b.loginDevice = &device
				b.mu.Unlock()
				return nil
			},
		})
		return map[string]bool{"started": true}, nil
	}
	if method == "continue_native_login" {
		if b.loginClient == nil {
			return nil, errors.New("no native login in progress")
		}
		var input map[string]string
		if err := json.Unmarshal(params, &input); err != nil {
			return nil, err
		}
		step, err := b.loginClient.DoInstagramCAALoginSteps(ctx, input)
		if err != nil {
			return nil, err
		}
		if step != nil {
			return map[string]any{"step": step}, nil
		}
		native := b.loginClient.GetInstagramNativeSession()
		if native == nil || native.Authorization == "" || native.UserID == "" {
			return nil, errors.New("native login completed without an authorization")
		}
		jar := b.loginClient.GetCookies()
		if missing := jar.GetMissingCookieNames(); len(missing) > 0 {
			return nil, fmt.Errorf("native login missing required cookies: %v", missing)
		}
		client := b.newClient(jar, native)
		viewer, mailbox, err := client.LoadIndex(ctx)
		if err != nil {
			return nil, fmt.Errorf("Instagram inbox load failed: %w", err)
		}
		if b.client != nil {
			b.client.Disconnect()
		}
		b.client, b.loginClient = client, nil
		b.mu.Lock()
		b.nativeSession = native
		b.mu.Unlock()
		b.connected = false
		return map[string]any{"viewer": viewer, "mailbox": mailbox}, nil
	}
	if method == "login_cookies" {
		var values map[cookies.MetaCookieName]string
		if err := json.Unmarshal(params, &values); err != nil {
			return nil, fmt.Errorf("invalid cookies: %w", err)
		}
		jar := &cookies.Cookies{Platform: types.Instagram}
		jar.UpdateValues(values)
		if missing := jar.GetMissingCookieNames(); len(missing) > 0 {
			return nil, fmt.Errorf("missing required cookies: %v", missing)
		}
		client := b.newClient(jar, nil)
		viewer, mailbox, err := client.LoadIndex(ctx)
		if err != nil {
			return nil, fmt.Errorf("Instagram login failed: %w", err)
		}
		if b.client != nil {
			b.client.Disconnect()
		}
		b.client = client
		b.mu.Lock()
		b.nativeSession = nil
		b.mu.Unlock()
		b.connected = false
		return map[string]any{"viewer": viewer, "mailbox": mailbox}, nil
	}
	if b.client == nil {
		return nil, errors.New("not logged in")
	}
	switch method {
	case "connect":
		if !b.connected {
			var req struct {
				SeqID     int64     `json:"seq_id"`
				Timestamp time.Time `json:"timestamp"`
			}
			if err := json.Unmarshal(params, &req); err != nil {
				return nil, err
			}
			if req.SeqID > 0 {
				if req.Timestamp.IsZero() {
					return nil, errors.New("checkpoint timestamp is required")
				}
				b.client.SetSeqID(req.SeqID, req.Timestamp)
			}
			b.connected = true
			go b.client.Connect(ctx)
		}
		return map[string]bool{"started": true}, nil
	case "typing":
		var req struct {
			ThreadID string `json:"thread_id"`
			Typing   bool   `json:"typing"`
		}
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		if req.ThreadID == "" {
			return nil, errors.New("thread_id is required")
		}
		if err := b.client.SetTyping(ctx, req.ThreadID, req.Typing); err != nil {
			return nil, err
		}
		return map[string]bool{"sent": true}, nil
	case "set_group_title":
		var req struct {
			ThreadID string `json:"thread_id"`
			Title    string `json:"title"`
		}
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		if req.ThreadID == "" || req.Title == "" {
			return nil, errors.New("thread ID and title are required")
		}
		if err := b.client.EditGroupTitle(ctx, req.ThreadID, req.Title); err != nil {
			return nil, err
		}
		return map[string]bool{"updated": true}, nil
	case "get_session":
		state, err := b.client.DumpState()
		if err != nil {
			return nil, err
		}
		b.mu.Lock()
		defer b.mu.Unlock()
		return map[string]any{"cookies": b.client.GetCookies().GetAll(), "state": state,
			"native_session": b.nativeSession, "device": b.loginDevice}, nil
	case "mailbox":
		return b.client.GetMailbox(ctx)
	case "get_thread":
		var req struct {
			ThreadID string `json:"thread_id"`
		}
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		if req.ThreadID == "" {
			return nil, errors.New("thread_id is required")
		}
		return b.client.GetThread(ctx, slidetypes.MakeGetThreadInfoRequest(req.ThreadID))
	case "paginate_messages":
		var req slidetypes.PaginateMessagesRequest
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		if req.ThreadID == "" {
			return nil, errors.New("thread id is required")
		}
		return b.client.PaginateMessages(ctx, &req)
	case "search_users":
		var req struct {
			Query string `json:"query"`
		}
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		if req.Query == "" {
			return nil, errors.New("query is required")
		}
		return b.client.SearchUsers(ctx, req.Query)
	case "send_text":
		var req slidetypes.SendTextRequest
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		return b.client.SendMessage(ctx, &req)
	case "upload_and_send":
		var req struct {
			ThreadID  string  `json:"thread_id"`
			ThreadKey int64   `json:"thread_key"`
			Filename  string  `json:"filename"`
			MIME      string  `json:"mime"`
			Data      []byte  `json:"data"`
			OfflineID string  `json:"offline_id"`
			ReplyID   *string `json:"reply_id"`
		}
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		if req.ThreadID == "" || req.ThreadKey == 0 || len(req.Data) == 0 || len(req.Data) > 16*1024*1024 {
			return nil, errors.New("invalid thread or media size")
		}
		media := &httpclient.MercuryUploadMedia{Filename: req.Filename, MimeType: req.MIME, MediaData: req.Data}
		attachment, err := b.client.GetHTTP().SendInstagramRUploadRequest(ctx, media)
		if err != nil {
			resp, fallbackErr := b.client.GetHTTP().SendMercuryUploadRequest(ctx, req.ThreadKey, media)
			if fallbackErr != nil {
				return nil, fallbackErr
			}
			if resp != nil && resp.Payload.RealMetadata != nil {
				attachment = resp.Payload.RealMetadata.GetFbId()
			}
		}
		if attachment == 0 {
			return nil, errors.New("Instagram did not return an attachment ID")
		}
		return b.client.SendMedia(ctx, &slidetypes.SendMediaRequest{
			AttachmentFBID: strconv.FormatInt(attachment, 10), ThreadID: req.ThreadID,
			OfflineThreadingID: req.OfflineID, ReplyToMessageID: req.ReplyID,
		})
	case "edit":
		var req slidetypes.EditMessageRequest
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		return b.client.EditMessage(ctx, &req)
	case "unsend":
		var req slidetypes.UnsendMessageRequest
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		return b.client.UnsendMessage(ctx, &req)
	case "react":
		var req slidetypes.CreateReactionRequest
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		return b.client.SendReaction(ctx, &req)
	case "mark_read":
		var req slidetypes.MarkReadRequest
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		return b.client.MarkRead(ctx, &req)
	case "mark_read_validation":
		var req slidetypes.MarkReadRequest
		if err := json.Unmarshal(params, &req); err != nil {
			return nil, err
		}
		return b.client.MarkReadValidation(ctx, &req)
	default:
		return nil, fmt.Errorf("unknown method %q", method)
	}
}

func (b *backend) newClient(jar *cookies.Cookies, native *types.InstagramNativeSession) *instameow.Client {
	return instameow.NewClient(instameow.ClientParams{
		Cookies: jar, Log: zerolog.Nop(), NativeSession: native,
		SaveNativeSession: func(_ context.Context, session *types.InstagramNativeSession) error {
			b.mu.Lock()
			b.nativeSession = session
			b.mu.Unlock()
			return nil
		},
		EventHandler: func(ctx context.Context, event slidetypes.ClientEvent) error {
			if _, ok := event.(*slidetypes.SeqIDUpdate); ok {
				return b.emitCheckpoint(ctx, event)
			}
			return b.emit(eventEnvelope(event))
		},
	})
}

func (b *backend) emitCheckpoint(ctx context.Context, event slidetypes.ClientEvent) error {
	id := b.ackCounter.Add(1)
	ack := make(chan struct{})
	b.acks.Store(id, ack)
	defer b.acks.Delete(id)
	envelope := eventEnvelope(event)
	envelope["event_id"] = id
	if err := b.emit(envelope); err != nil {
		return err
	}
	timer := time.NewTimer(90 * time.Second)
	defer timer.Stop()
	select {
	case <-ack:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return errors.New("timed out waiting for sequence acknowledgement")
	}
}

func eventEnvelope(event slidetypes.ClientEvent) map[string]any {
	var kind string
	var data any = event
	switch evt := event.(type) {
	case *slidetypes.Delta:
		kind = "delta"
		data = map[string]any{
			"type": evt.TypeName, "seq_id": evt.UQSeqID,
			"thread_id": evt.ThreadIGID, "data": evt.Data,
		}
	case *slidetypes.Connected:
		kind = "connected"
	case *slidetypes.Disconnected:
		kind = "disconnected"
		data = map[string]any{"failure_count": evt.FailureCount}
	case *slidetypes.AuthError:
		kind = "auth_error"
		data = nil
	case *slidetypes.SeqIDUpdate:
		kind = "sequence"
		data = map[string]any{"seq_id": evt.SeqID, "timestamp": evt.Timestamp}
	case *slidetypes.ReconnectionStateUpdate:
		kind = "reconnection_state"
	case *slidetypes.ResnapshotRequired:
		kind = "resnapshot_required"
	case *slidetypes.TypingNotification:
		kind = "typing"
		data = map[string]any{"thread_id": evt.ThreadID, "sender_id": evt.SenderID,
			"activity_status": evt.ActivityStatus}
	default:
		kind = "unknown"
		data = nil
	}
	return map[string]any{"event": kind, "data": data}
}

func serve(ctx context.Context, input io.Reader, output io.Writer) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	encoder := json.NewEncoder(output)
	var outputLock sync.Mutex
	write := func(value any) error {
		outputLock.Lock()
		defer outputLock.Unlock()
		return encoder.Encode(value)
	}
	b := &backend{emit: write}
	defer func() {
		if b.client != nil {
			b.client.Disconnect()
		}
	}()
	scanner := bufio.NewScanner(input)
	scanner.Buffer(make([]byte, 4096), 24*1024*1024)
	for scanner.Scan() {
		var req request
		resp := response{}
		if err := json.Unmarshal(scanner.Bytes(), &req); err != nil {
			resp.Error = "invalid request JSON"
		} else {
			resp.ID = req.ID
			result, err := b.call(ctx, req.Method, req.Params)
			if err != nil {
				resp.Error = err.Error()
			} else {
				resp.Result = result
			}
		}
		if err := write(resp); err != nil {
			return err
		}
	}
	return scanner.Err()
}

func main() {
	if err := serve(context.Background(), os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
