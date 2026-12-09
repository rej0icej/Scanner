import fonbet_scanner as F
F.DEC_CARE={2:0.50,3:0.40}; F.DEC_TAKE={2:0.99,3:0.99}
fc=open('simfc.py').read().split('u=dict(')[0].replace('risky=True','risky=False').replace('league="Лига Про"','league="Чехия"')
src=open('simtrack2.py').read().replace("exec(open('simfc.py').read().split('u=dict(')[0])","exec(fc)")
exec(src)
