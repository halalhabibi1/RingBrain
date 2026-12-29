"""Twin caller v3 speed profiles. Original code, no copied repo code.
Ideas informed by Pipecat/LiveKit turn-taking + whisper.cpp/Silero research.
Any Mac: conservative defaults, scale by RAM/chip, never require GPU/cloud.
"""
PROFILES={
 'slow':dict(silence_secs=.75,speculative=False,barge=False,whisper_model='tiny.en',beam=1,answer_words=10),
 'balanced':dict(silence_secs=.55,speculative=True,speculative_after=.30,barge=False,whisper_model='base.en',beam=1,answer_words=14),
 'fast':dict(silence_secs=.45,speculative=True,speculative_after=.25,barge=True,whisper_model='small.en',beam=1,answer_words=16),
}
def profile(ram_gb=8,apple_silicon=True):
 if ram_gb>=16 and apple_silicon: return 'fast',PROFILES['fast']
 if ram_gb>=8: return 'balanced',PROFILES['balanced']
 return 'slow',PROFILES['slow']
COMPLETE_END=('?','.','!','thanks','thank you','yes','no','sure','okay')
INCOMPLETE=(' and',' but',' because',' so',' um',' uh',' like',' the',' to')
def endpoint_silence(text='',base=.55):
 t=text.strip().lower()
 if t.endswith(INCOMPLETE): return base+.35
 if t.endswith(COMPLETE_END) or len(t.split())<=3: return max(.35,base-.15)
 return base
def latency_budget(profile_name='balanced'):
 p=PROFILES[profile_name]
 return dict(endpoint=p['silence_secs'],stt='speculative overlap' if p['speculative'] else 'after endpoint',brain='parent Muse poll+compose (hard limit)',tts_first_byte='~0.44-0.64s measured',copies='1 fact / 2 novel')
