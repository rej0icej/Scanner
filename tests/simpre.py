import random, fonbet_scanner as F
F.BOARD=False; random.seed(2)
class TG:
    def send(s,t,route=None,chat=None): print("TG>", t)
db=F.db_open(); tt=F.TTScanner(db,TG())
strength={"Бойко А":0.56,"Ильин А":0.47,"Лебедев Д А":0.52,"Гульницкий В":0.48,"Кальницкий Р":0.5,"Киреенко В":0.49}
names=list(strength)
for i in range(300):
    a,b=random.sample(names,2); p=strength[a]/(strength[a]+strength[b])
    sp=F.tt_set_prob(0,0,p); seq=""
    while max(seq.count("1"),seq.count("2"))<3: seq+="1" if random.random()<sp else "2"
    tt.hist.add(dict(id=20000+i,t1=a,t2=b,done=[(11,8) if c=="1" else (8,11) for c in seq]),True,"Лига Про")
print("elo", {k: round(v) for k,v in tt.hist.elo.items()})
now=F.time.time()
t=dict(id=77,t1="Бойко А",t2="Ильин А",s1=0,s2=0,done=[],cur_no=1,cur=(0,0),fin=False,started=False,
       p1=2.0,p2=1.75,sets_odds={},league="Лига Про А6",risky=True,start=now+300)
tt.last[77]=t; tt.pre(t)
t2=dict(t,id=78,t1="Лебедев Д А",t2="Кальницкий Р",p1=1.9,p2=1.9,start=now+900); tt.last[78]=t2; tt.pre(t2)
t3=dict(t,id=79,t1="Новый И",t2="Ильин А",p1=1.5,p2=2.5,start=now+600); tt.last[79]=t3; tt.pre(t3)
print(F.bot_answer("прогноз",None,tt)); print(F.bot_answer("кальниц",type("X",(),{"last":{}})(),tt))
print(db.execute("select market,sel,odd,ev,stake from bets").fetchall())
t4=dict(t,id=80,t1="Лебедев Д А",t2="Гульницкий В",p1=2.6,p2=1.5,start=now+200); tt.last[80]=t4; tt.pre(t4)
print(db.execute("select market,sel,odd,ev,stake from bets").fetchall())
