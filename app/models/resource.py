from datetime import datetime, timezone
from app.extensions import db

class Resource(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True) 
    resource_type = db.Column(db.String(50))
    topic = db.Column(db.String(250))
    file_url = db.Column(db.String(250), nullable=True) 
    content_json = db.Column(db.Text, nullable=True)
    telemetry_json = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    is_favorite = db.Column(db.Boolean, default=False, nullable=False)

    @classmethod
    def visible_filter(cls):
        """Exclude legacy summary rows and explanations without saved content."""
        return db.and_(
            db.or_(cls.resource_type.is_(None), cls.resource_type != 'summary'),
            db.not_(
                db.and_(
                    cls.resource_type == 'explanation',
                    db.or_(cls.content_json.is_(None), cls.content_json == ''),
                )
            ),
        )

    @classmethod
    def visible_for_user(cls, user_id):
        """Return a query of resources visible in dashboard and profile counts."""
        return cls.query.filter(cls.user_id == user_id, cls.visible_filter())
