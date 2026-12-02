/* Diagnostic builds only. Timings are backend-local and reported per transaction. */
#include "access/xact.h"
#include "portability/instr_time.h"

typedef struct PageProfileSample
{
	instr_time	requested;
	instr_time	acquired;
	bool		active;
} PageProfileSample;

static uint64 profileLoads;
static uint64 profileDistanceCalls;
static uint64 profileAcquireNs;
static uint64 profileHeldNs;
static bool profileRegistered;

static void
PageProfileXact(XactEvent event, void *arg)
{
	if (event != XACT_EVENT_COMMIT && event != XACT_EVENT_PARALLEL_COMMIT &&
		event != XACT_EVENT_ABORT && event != XACT_EVENT_PARALLEL_ABORT &&
		event != XACT_EVENT_PREPARE)
		return;
	if (profileLoads > 0)
		elog(LOG, "PGV_PAGE_PROFILE loads=" UINT64_FORMAT " distance_calls=" UINT64_FORMAT
			 " acquire_ns=" UINT64_FORMAT " held_ns=" UINT64_FORMAT,
			 profileLoads, profileDistanceCalls, profileAcquireNs, profileHeldNs);
	profileLoads = profileDistanceCalls = profileAcquireNs = profileHeldNs = 0;
}

static inline void
PageProfileLock(Buffer buf, PageProfileSample *sample, bool candidate)
{
	sample->active = candidate;
	if (!candidate)
	{
		LockBuffer(buf, BUFFER_LOCK_SHARE);
		return;
	}
	if (!profileRegistered)
	{
		RegisterXactCallback(PageProfileXact, NULL);
		profileRegistered = true;
	}
	profileDistanceCalls++;
	INSTR_TIME_SET_CURRENT(sample->requested);
	LockBuffer(buf, BUFFER_LOCK_SHARE);
	INSTR_TIME_SET_CURRENT(sample->acquired);
}

static inline void
PageProfileUnlock(Buffer buf, const PageProfileSample *sample)
{
	instr_time	releasing;
	instr_time	acquiring;

	if (!sample->active)
	{
		UnlockReleaseBuffer(buf);
		return;
	}
	acquiring = sample->acquired;
	INSTR_TIME_SET_CURRENT(releasing);
	UnlockReleaseBuffer(buf);
	INSTR_TIME_SUBTRACT(releasing, sample->acquired);
	INSTR_TIME_SUBTRACT(acquiring, sample->requested);
	profileLoads++;
	profileHeldNs += INSTR_TIME_GET_NANOSEC(releasing);
	profileAcquireNs += INSTR_TIME_GET_NANOSEC(acquiring);
}
