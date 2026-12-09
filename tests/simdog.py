import fonbet_scanner as F
fc=open('simfc.py').read().split('u=dict(')[0].replace('3:(1.7,2.1)','3:(1.3,3.2)').replace('tover=1.85,tunder=1.9','tover=1.3,tunder=3.0')
src=open('simtrack2.py').read().replace("exec(open('simfc.py').read().split('u=dict(')[0])","exec(fc)")
exec(src)
