package main

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"go.mau.fi/mautrix-meta/pkg/instameow/slidetypes"
)

func TestServeRejectsInvalidAndUnauthenticatedRequests(t *testing.T) {
	input := strings.NewReader("not-json\n" +
		`{"id":1,"method":"mailbox"}` + "\n" +
		`{"id":2,"method":"login_cookies","params":{"sessionid":"secret"}}` + "\n")
	var output bytes.Buffer
	if err := serve(context.Background(), input, &output); err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(output.String()), "\n")
	if len(lines) != 3 {
		t.Fatalf("got %d responses", len(lines))
	}
	for _, line := range lines {
		var response response
		if err := json.Unmarshal([]byte(line), &response); err != nil {
			t.Fatal(err)
		}
		if response.Error == "" {
			t.Fatalf("expected error in %s", line)
		}
	}
	if strings.Contains(output.String(), "secret") {
		t.Fatal("response leaked cookie")
	}
}

func TestDeltaEnvelopeIncludesEventData(t *testing.T) {
	evt := &slidetypes.Delta{
		TypeName: "SlideUQPPNewMessage", UQSeqID: 42, ThreadIGID: "thread",
		Data: &slidetypes.NewMessageEvent{Message: &slidetypes.Message{ID: "message"}},
	}
	data, err := json.Marshal(eventEnvelope(evt))
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(data, []byte(`"thread_id":"thread"`)) ||
		!bytes.Contains(data, []byte(`"id":"message"`)) {
		t.Fatalf("missing event data: %s", data)
	}
}

func TestNativeLoginLifecycleWithoutNetwork(t *testing.T) {
	b := &backend{emit: func(any) error { return nil }}
	ctx := context.Background()
	if _, err := b.call(ctx, "continue_native_login", json.RawMessage(`{}`)); err == nil {
		t.Fatal("expected error before starting login")
	}
	if _, err := b.call(ctx, "start_native_login", json.RawMessage(`{}`)); err != nil {
		t.Fatal(err)
	}
	if _, err := b.call(ctx, "cancel_native_login", nil); err != nil {
		t.Fatal(err)
	}
	if _, err := b.call(ctx, "continue_native_login", json.RawMessage(`{}`)); err == nil {
		t.Fatal("expected error after cancelling login")
	}
}

func TestReadValidationTimestampFormat(t *testing.T) {
	var request slidetypes.MarkReadRequest
	if err := json.Unmarshal([]byte(`{"metadata":{"ig_thread_igid":"thread"},`+
		`"data":{"message_id":"message","message_timestamp_ms":"1700000000000"}}`), &request); err != nil {
		t.Fatal(err)
	}
	if request.Data.MessageTimestampMS.UnixMilli() != 1700000000000 {
		t.Fatalf("unexpected timestamp: %v", request.Data.MessageTimestampMS)
	}
}

func TestSequenceWaitsForAcknowledgement(t *testing.T) {
	emitted := make(chan map[string]any, 1)
	b := &backend{emit: func(event any) error {
		emitted <- event.(map[string]any)
		return nil
	}}
	done := make(chan error, 1)
	go func() {
		done <- b.emitCheckpoint(context.Background(), &slidetypes.SeqIDUpdate{
			SeqID: 42, Timestamp: time.Now(),
		})
	}()
	event := <-emitted
	select {
	case <-done:
		t.Fatal("checkpoint returned before acknowledgement")
	default:
	}
	params, err := json.Marshal(map[string]any{"event_id": event["event_id"]})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = b.call(context.Background(), "ack_event", params); err != nil {
		t.Fatal(err)
	}
	if err = <-done; err != nil {
		t.Fatal(err)
	}
}
