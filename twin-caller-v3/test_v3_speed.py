from v3_speed import *
assert profile(4)[0]=='slow'; assert profile(8)[0]=='balanced'; assert profile(16)[0]=='fast'
assert endpoint_silence('what is my school?')<endpoint_silence('I was going to')
assert latency_budget()['copies'].startswith('1')
print('V3 PASS')
