CREATE TABLE IF NOT EXISTS users (
  user_id INT AUTO_INCREMENT PRIMARY KEY,
  full_name VARCHAR(120) NOT NULL,
  email VARCHAR(254) NOT NULL UNIQUE,
  password VARCHAR(255) NOT NULL,
  role VARCHAR(20) NOT NULL DEFAULT 'student',
  department VARCHAR(100) NULL,
  semester INT NULL,
  active BOOLEAN NOT NULL DEFAULT TRUE,
  session_version INT UNSIGNED NOT NULL DEFAULT 1,
  department_verified BOOLEAN NOT NULL DEFAULT FALSE,
  requested_department VARCHAR(100) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS departments (
  code VARCHAR(100) PRIMARY KEY, name VARCHAR(120) NOT NULL, active BOOLEAN NOT NULL DEFAULT TRUE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO departments (code, name) VALUES
  ('computer-science', 'Computer Science'), ('information-technology', 'Information Technology'),
  ('management', 'Management');

CREATE TABLE IF NOT EXISTS semesters (
  number INT PRIMARY KEY, active BOOLEAN NOT NULL DEFAULT TRUE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO semesters (number) VALUES (1),(2),(3),(4),(5),(6),(7),(8),(9),(10);

CREATE TABLE IF NOT EXISTS subjects (
  name VARCHAR(120) PRIMARY KEY, active BOOLEAN NOT NULL DEFAULT TRUE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
INSERT IGNORE INTO subjects (name) VALUES
  ('Data Structures'), ('Database Management Systems'), ('Computer Networks'),
  ('Operating Systems'), ('Java');

CREATE TABLE IF NOT EXISTS resources (
  resource_id INT AUTO_INCREMENT PRIMARY KEY,
  title VARCHAR(180) NOT NULL, department VARCHAR(100) NULL,
  subject VARCHAR(120) NOT NULL, semester INT NOT NULL, resource_type VARCHAR(40) NOT NULL,
  file_name VARCHAR(255) NOT NULL, file_path VARCHAR(500) NOT NULL,
  uploaded_by INT NOT NULL, uploaded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  approved BOOLEAN NOT NULL DEFAULT FALSE,
  FOREIGN KEY (uploaded_by) REFERENCES users(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS question_papers (
  paper_id INT AUTO_INCREMENT PRIMARY KEY,
  title VARCHAR(180) NOT NULL, department VARCHAR(100) NOT NULL,
  subject VARCHAR(120) NOT NULL, semester INT NOT NULL, exam_type VARCHAR(40) NOT NULL,
  exam_year SMALLINT NOT NULL, file_name VARCHAR(255) NOT NULL, file_path VARCHAR(500) NOT NULL,
  uploaded_by INT NOT NULL, uploaded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (uploaded_by) REFERENCES users(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS skills (
  skill_id INT AUTO_INCREMENT PRIMARY KEY,
  owner_id INT NOT NULL, skill_name VARCHAR(100) NOT NULL, category VARCHAR(30) NOT NULL,
  level VARCHAR(20) NOT NULL, description TEXT NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (owner_id) REFERENCES users(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS skill_requests (
  request_id INT AUTO_INCREMENT PRIMARY KEY,
  skill_id INT NOT NULL, requester_id INT NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'pending',
  delivery VARCHAR(10), session_time DATETIME, meet_link VARCHAR(500), resource_link VARCHAR(500),
  file_name VARCHAR(255), file_path VARCHAR(500), teacher_note VARCHAR(500), rating TINYINT,
  feedback VARCHAR(500), created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  declined_at DATETIME NULL, attempt INT UNSIGNED NOT NULL DEFAULT 1,
  UNIQUE (skill_id, requester_id),
  FOREIGN KEY (skill_id) REFERENCES skills(skill_id) ON DELETE CASCADE,
  FOREIGN KEY (requester_id) REFERENCES users(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS skill_interests (
  user_id INT NOT NULL, skill_name VARCHAR(100) NOT NULL,
  PRIMARY KEY (user_id, skill_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS lost_found_items (
  item_id INT AUTO_INCREMENT PRIMARY KEY,
  item_type VARCHAR(10) NOT NULL, title VARCHAR(100) NOT NULL, category VARCHAR(30) NOT NULL,
  description TEXT NOT NULL, location VARCHAR(100) NOT NULL, event_date DATE NOT NULL,
  status VARCHAR(20) NOT NULL DEFAULT 'open', verify_question VARCHAR(255), verify_answer VARCHAR(255),
  photo_name VARCHAR(255), photo_path VARCHAR(500),
  reported_by INT NOT NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (reported_by) REFERENCES users(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS lost_found_claims (
  claim_id INT AUTO_INCREMENT PRIMARY KEY,
  item_id INT NOT NULL,
  claimed_by INT NOT NULL,
  identifying_details VARCHAR(1000) NULL,
  verification_passed BOOLEAN NOT NULL DEFAULT FALSE,
  status VARCHAR(20) NOT NULL DEFAULT 'pending',
  submitted_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_at DATETIME NULL,
  closed_at DATETIME NULL,
  INDEX (item_id, status),
  INDEX (claimed_by, claim_id),
  FOREIGN KEY (item_id) REFERENCES lost_found_items(item_id) ON DELETE CASCADE,
  FOREIGN KEY (claimed_by) REFERENCES users(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS teacher_slots (
  slot_id INT AUTO_INCREMENT PRIMARY KEY, teacher_id INT NOT NULL,
  weekday TINYINT UNSIGNED NOT NULL, start_time TIME NOT NULL, end_time TIME NOT NULL,
  room VARCHAR(120) NOT NULL,
  UNIQUE (teacher_id, weekday, start_time, end_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS announcements (
  announcement_id INT AUTO_INCREMENT PRIMARY KEY,
  title VARCHAR(180) NOT NULL, body TEXT NOT NULL, department VARCHAR(100),
  category VARCHAR(30) NOT NULL DEFAULT 'Academic', urgent BOOLEAN NOT NULL DEFAULT FALSE,
  posted_by INT NOT NULL, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (posted_by) REFERENCES users(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS notifications (
  notification_id INT AUTO_INCREMENT PRIMARY KEY, user_id INT NOT NULL,
  message VARCHAR(255) NOT NULL, destination VARCHAR(30) NOT NULL,
  announcement_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, read_at DATETIME NULL,
  INDEX (user_id, read_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS upload_cleanup (
  file_path VARCHAR(500) COLLATE utf8mb4_bin PRIMARY KEY
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
