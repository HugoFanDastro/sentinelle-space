from sqlalchemy import Column, String, Boolean, Text, DateTime
from sqlalchemy.ext.declarative import declarative_base
from datetime import datetime

Base = declarative_base()


class SchedulerState(Base):
    __tablename__ = 'scheduler_states'

    job_id = Column(String(255), primary_key=True)
    module_name = Column(String(100), nullable=False)
    job_type = Column(String(50), nullable=False)  # 'recurring' ou 'one_time'
    config = Column(Text, nullable=False)  # JSON
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)