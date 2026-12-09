import time, random, fonbet_scanner as F
F.BOARD=False
class TG:
    def send(s,t,route=None,chat=None): print("TG>", t)
db=F.db_open(); tt=F.TTScanner(db,TG())
t=dict(id=5,t1="Бойко А",t2="Ильин А",s1=1,s2=0,done=[(11,8)],cur_no=2,cur=(4,6),fin=False,started=True,
       p1=1.6,p2=2.3,sets_odds={2:(2.2,1.6),3:(1.7,2.1)},p1_open=1.7,p2_open=2.1,league="Лига Про",risky=True,
       tline="74.5",tover=2.15,tunder=1.65)
tt.last[5]=t
t0=time.time(); t["pr"]=tt.probs(t); print("ms", round((time.time()-t0)*1000))
t0=time.time(); t["cur"]=(5,6); t["pr"]=tt.probs(t); print("ms next point", round((time.time()-t0)*1000))
print(F.tt_prob_line(t))
d=F.tt_total_dist(dict(t,done=[],cur=(0,0),s1=0,s2=0),0.5); z=sum(d.values()); print("z",round(z,4),"mean",round(sum(n*v for n,v in d.items())/z,1), "min",min(d),"max",max(d))
print(F.tt_view(tt)[0])
tt.value(t); print(db.execute("select market,sel,line,odd,ev from bets").fetchall())
# settle totals
t2=dict(t,s1=3,s2=1,done=[(11,8),(9,11),(11,7),(12,10)],fin=True); prev=dict(t)
tt.settle_sets(t2,prev); print(db.execute("select market,sel,result,pnl from bets").fetchall())
