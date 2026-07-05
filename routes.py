-- USERS
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(50) UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role VARCHAR(20) NOT NULL,
    team_id INTEGER
);

-- TEAMS
CREATE TABLE IF NOT EXISTS teams (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    capital VARCHAR(20) DEFAULT '$500M',
    deployed VARCHAR(20) DEFAULT '$0M',
    available VARCHAR(20) DEFAULT '$500M',
    status VARCHAR(20) DEFAULT 'INACTIVE',
    current_stage VARCHAR(50) DEFAULT 'Not started'
);

-- COMPANIES
CREATE TABLE IF NOT EXISTS companies (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    sector VARCHAR(50),
    revenue VARCHAR(20),
    ebitda VARCHAR(20),
    margin VARCHAR(10),
    score INTEGER,
    description TEXT,
    opportunity TEXT,
    highlights TEXT[],
    risks TEXT[]
);

-- THESIS SUBMISSIONS
CREATE TABLE IF NOT EXISTS thesis_submissions (
    id SERIAL PRIMARY KEY,
    team_id INTEGER UNIQUE REFERENCES teams(id),
    selected_thesis VARCHAR(100),
    report TEXT,
    submitted_at TIMESTAMP
);

-- PORTFOLIO
CREATE TABLE IF NOT EXISTS portfolio (
    id SERIAL PRIMARY KEY,
    team_id INTEGER REFERENCES teams(id),
    company_id INTEGER REFERENCES companies(id),
    status VARCHAR(30) DEFAULT 'CIM_REQUESTED',
    invested_amount VARCHAR(20),
    requested_at TIMESTAMP,
    UNIQUE(team_id, company_id)
);

-- QUALITY OF EARNINGS
CREATE TABLE IF NOT EXISTS quality_of_earnings (
    id SERIAL PRIMARY KEY,
    team_id INTEGER REFERENCES teams(id),
    company_id INTEGER REFERENCES companies(id),
    reported_ebitda VARCHAR(20),
    adjusted_ebitda VARCHAR(20),
    revenue_growth VARCHAR(20),
    one_time_items VARCHAR(20),
    earnings_assessment TEXT,
    investment_rationale TEXT,
    submitted_at TIMESTAMP,
    UNIQUE(team_id, company_id)
);

-- TEAM ACTIVITIES
CREATE TABLE IF NOT EXISTS team_activities (
    id SERIAL PRIMARY KEY,
    team_id INTEGER REFERENCES teams(id),
    action VARCHAR(100),
    detail TEXT,
    created_at TIMESTAMP
);

-- MACRO CONDITIONS
CREATE TABLE IF NOT EXISTS macro_conditions (
    id SERIAL PRIMARY KEY,
    interest_rate FLOAT DEFAULT 5.5,
    inflation_rate FLOAT DEFAULT 3.5,
    unemployment_rate FLOAT DEFAULT 4.5,
    consumer_confidence FLOAT DEFAULT 85,
    week INTEGER DEFAULT 1,
    updated_at TIMESTAMP
);

-- ECONOMIC BRIEFINGS
CREATE TABLE IF NOT EXISTS economic_briefings (
    id SERIAL PRIMARY KEY,
    title VARCHAR(200),
    tag VARCHAR(50),
    body TEXT,
    impact TEXT,
    week VARCHAR(20)
);

-- INDUSTRY CONDITIONS
CREATE TABLE IF NOT EXISTS industry_conditions (
    id SERIAL PRIMARY KEY,
    sector VARCHAR(50),
    status VARCHAR(20),
    summary TEXT,
    ebitda_range VARCHAR(20),
    multiple VARCHAR(10)
);

-- MARKET ALERTS
CREATE TABLE IF NOT EXISTS market_alerts (
    id SERIAL PRIMARY KEY,
    type VARCHAR(50),
    title VARCHAR(200),
    sectors TEXT,
    color VARCHAR(10),
    detail TEXT,
    week VARCHAR(20)
);

-- SEED USERS
INSERT INTO users (username, password_hash, role, team_id) VALUES
('admin', '$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewdBPj4J/HS.iKIi', 'admin', NULL),
('team1', '$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewdBPj4J/HS.iKIi', 'team', 1),
('team2', '$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewdBPj4J/HS.iKIi', 'team', 2),
('team3', '$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewdBPj4J/HS.iKIi', 'team', 3),
('team4', '$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewdBPj4J/HS.iKIi', 'team', 4),
('team5', '$2b$12$LQv3c1yqBWVHxkd0LHAkCOYz6TtxMQJqhN8/LewdBPj4J/HS.iKIi', 'team', 5)
ON CONFLICT (username) DO NOTHING;

-- SEED TEAMS
INSERT INTO teams (name, status) VALUES
('Team 1', 'INACTIVE'),
('Team 2', 'INACTIVE'),
('Team 3', 'INACTIVE'),
('Team 4', 'INACTIVE'),
('Team 5', 'INACTIVE')
ON CONFLICT DO NOTHING;

-- SEED MACRO CONDITIONS
INSERT INTO macro_conditions (interest_rate, inflation_rate, unemployment_rate, consumer_confidence, week)
VALUES (5.5, 3.5, 4.5, 85, 1);

-- SEED INDUSTRY CONDITIONS
INSERT INTO industry_conditions (sector, status, summary, ebitda_range, multiple) VALUES
('HEALTHCARE', 'FAVORABLE', 'Regulatory environment stable. CMS reimbursement rates increased 2.1%. M&A activity picking up in diagnostics and specialty pharma.', '18–24%', '9.2x'),
('TECHNOLOGY / IT', 'NEUTRAL', 'Tech sector credit freeze lifting gradually. SaaS multiples compressing from peak valuations.', '22–35%', '11.4x'),
('MANUFACTURING', 'CAUTIOUS', 'Supply chain disruption active — COGS elevated 3–5% across consumer-facing manufacturers.', '10–16%', '7.1x'),
('CONSUMER & RETAIL', 'CAUTIOUS', 'Consumer spending contraction visible in discretionary categories. Staples performing well.', '8–14%', '6.8x'),
('PROF / BUSINESS SERVICES', 'FAVORABLE', 'Labor shortage shock creating pricing power for staffing and consulting firms.', '14–22%', '8.6x')
ON CONFLICT DO NOTHING;

-- SEED COMPANIES
INSERT INTO companies (name, sector, revenue, ebitda, margin, score) VALUES
('PEDEVCO Corp.', 'TECH / IT', '$45.8M', '$34.0M', '74%', 78),
('ZimVie Inc.', 'HEALTHCARE', '$145.3M', '$24.3M', '17%', 66),
('Suja Life LLC', 'CONSUMER & RETAIL', '$82.5M', '$11.4M', '14%', 69),
('MedCore Systems', 'HEALTHCARE', '$38.5M', '$14.5M', '38%', 81),
('AlphaBridge Logistics', 'MANUFACTURING', '$18.4M', '$4.8M', '26%', 72),
('Precision Parts Co.', 'MANUFACTURING', '$24.1M', '$5.1M', '21%', 68),
('StratEdge Consulting', 'PROF / BUSINESS SERVICES', '$28.4M', '$8.8M', '31%', 70),
('CyberShield Inc.', 'TECH / IT', '$28.9M', '$13.3M', '46%', 85),
('MidWest Steel Works', 'MANUFACTURING', '$31.2M', '$6.0M', '19%', 61),
('CarePath Analytics', 'HEALTHCARE', '$22.8M', '$8.6M', '38%', 77),
('BioRx Solutions', 'HEALTHCARE', '$55.5M', '$18.3M', '33%', 83),
('DataBridge Partners', 'PROF / BUSINESS SERVICES', '$19.8M', '$6.6M', '33%', 76)
ON CONFLICT DO NOTHING;