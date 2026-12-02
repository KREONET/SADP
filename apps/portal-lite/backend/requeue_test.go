package main

import "testing"

func TestStartupResumeContinuesPastFullQueue(t *testing.T) {
	client := &forgejoClient{queue: make(chan string, 1)}
	api, _ := newTestAPI(t, client)
	for _, id := range []string{"first", "second", "third"} {
		if err := api.store.create(sampleRequest(id, stateReceived), "", ""); err != nil {
			t.Fatal(err)
		}
	}
	if resumed, deferred := resumeUnfinished(api); resumed != 1 || deferred != 2 {
		t.Fatalf("시작 재개=%d 보류=%d, want 1, 2", resumed, deferred)
	}
	// 첫 요청을 처리 중인 동안 다음 주기가 빈 한 칸을 채우고 세 번째 요청을 보류한다.
	if id := <-client.queue; id != "first" {
		t.Fatalf("첫 요청=%q", id)
	}
	client.beginQueued("first")
	if queued, deferred := client.requeueInFlight(); queued != 1 || deferred != 1 {
		t.Fatalf("첫 주기 재큐=%d 보류=%d, want 1, 1", queued, deferred)
	}
	if err := api.store.update(sampleRequest("first", stateDeployed)); err != nil {
		t.Fatal(err)
	}
	if client.finishQueued("first") {
		t.Fatal("첫 요청이 두 번 예약됨")
	}
	if id := <-client.queue; id != "second" {
		t.Fatalf("두 번째 요청=%q", id)
	}
	client.beginQueued("second")
	if queued, deferred := client.requeueInFlight(); queued != 1 || deferred != 0 {
		t.Fatalf("다음 주기 재큐=%d 보류=%d, want 1, 0", queued, deferred)
	}
	if id := <-client.queue; id != "third" {
		t.Fatalf("마지막 요청=%q", id)
	}
}

func TestRequeueInFlightPicksUpStrandedRequests(t *testing.T) {
	client := &forgejoClient{queue: make(chan string, 8)}
	api, _ := newTestAPI(t, client)
	pendingSecret := sampleRequest("pending-secret", stateReceived)
	pendingSecret.SecretWritePending = true
	for _, request := range []deploymentRequest{
		sampleRequest("received", stateReceived),
		sampleRequest("failed", stateFailed),
		sampleRequest("deleting", stateDeleting),
		sampleRequest("approval", statePROpen),
		pendingSecret,
		sampleRequest("building", stateBuilding),
	} {
		if err := api.store.create(request, "", ""); err != nil {
			t.Fatal(err)
		}
	}
	if queued, deferred := client.requeueInFlight(); queued != 3 || deferred != 0 || len(client.queue) != 3 {
		t.Fatalf("재큐=%d 보류=%d 대기열=%d, want 3, 0, 3", queued, deferred, len(client.queue))
	}
	for _, want := range []string{"received", "deleting", "building"} {
		if got := <-client.queue; got != want {
			t.Fatalf("재큐된 요청=%q, want %q", got, want)
		}
	}
}

func TestRequeueInFlightDoesNotRerunProcessing(t *testing.T) {
	client := &forgejoClient{queue: make(chan string, 1)}
	api, _ := newTestAPI(t, client)
	request := sampleRequest("processing", stateBuilding)
	if err := api.store.create(request, "", ""); err != nil {
		t.Fatal(err)
	}
	if err := client.enqueue(request.ID); err != nil {
		t.Fatal(err)
	}
	client.beginQueued(<-client.queue)
	if queued, deferred := client.requeueInFlight(); queued != 0 || deferred != 0 || len(client.queue) != 0 {
		t.Fatalf("재큐=%d 보류=%d 대기열=%d, want 0, 0, 0", queued, deferred, len(client.queue))
	}
	request.State = stateFailed
	if err := api.store.update(request); err != nil {
		t.Fatal(err)
	}
	if client.finishQueued(request.ID) {
		t.Fatal("주기 재큐가 처리 중인 작업에 재실행을 예약함")
	}
	if queued, err := client.requeueIfInFlight(request.ID); queued || err != nil {
		t.Fatalf("목록 조회 이후 실패한 요청 재큐=%v err=%v", queued, err)
	}
}
