import time as _t, random, fonbet_scanner as F
T=[1_796_900_000.0]; _t.time=lambda: T[0]
F.DIR='.'
class TG:
    def send(self, text, route=None, chat=None): print("TG>", route, text.replace("\n"," | "))
cy=F.CyberScanner(F.db_open("cyber"), TG())
random.seed(5)
# база: 20 прошлых матчей у каждого
for i in range(40):
    a,b=random.sample(["Henry","Boss","Kray","Lion"],2)
    cy.db.execute("INSERT INTO cy_match VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(1000+i,T[0]-3600*random.random()*48,"Киберфутбол. Battle 2x4 мин",8,a,b,random.randint(0,5) if a=="Henry" else random.randint(0,3),random.randint(0,3),None,None,None,None,None,None))
sports=[{"id":1,"name":"Футбол"},{"id":11,"parentId":1,"name":"Киберфутбол. Battle 2x4 мин"}]
ev=[{"id":7,"sportId":11,"team1":"Италия (Henry)","team2":"Испания (Boss)","place":"live","startTime":T[0]}]
line=F.Line(); first=[True]
def step(sec,s1,s2,comm="",gone=False):
    T[0]+=20
    if gone:
        line.events.pop(7,None); cy.process(line); return
    d={"eventMiscs":[{"id":7,"score1":s1,"score2":s2,"comment":comm,"timerSeconds":sec,"timerUpdateTimestampMsec":T[0]*1000,"timerDirection":1}],
       "customFactors":[{"e":7,"factors":[{"f":921,"v":1.8},{"f":922,"v":4.2},{"f":923,"v":3.6},{"f":930,"v":1.85,"pt":"6.5"},{"f":931,"v":1.95}]}]}
    if first[0]: d.update(sports=sports,events=ev); first[0]=False
    line.apply(d,False); cy.process(line)
step(20,0,0); step(120,1,0); step(240,1,1,"перерыв"); step(300,2,1); step(470,3,1)
step(0,0,0,gone=True); T[0]+=60; cy.process(line)
print(cy.report())
print(cy.db.execute("select n1,n2,g1,g2,p1,x,p2,tline from cy_match where id=7").fetchall())
