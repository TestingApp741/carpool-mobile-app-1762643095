import logging
from datetime import datetime, timedelta
from typing import List, Optional, Dict, Any

from flask import Blueprint, request, jsonify, current_app
from flask_jwt_extended import jwt_required, get_jwt_identity

from backend.auth import get_user_by_id
from backend.database import db, Ride, RideParticipant, User
from backend.gps import GPSService, GPSData
from backend.route_optimization import RouteOptimizer
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import and_, or_

rides_bp = Blueprint('rides', __name__, url_prefix='/api/rides')

logger = logging.getLogger(__name__)


class RideService:
    def __init__(self):
        self.gps_service = GPSService()
        self.route_optimizer = RouteOptimizer()

    def create_ride(self, driver_id: int, origin: Dict[str, float], destination: Dict[str, float],
                    departure_time: datetime, available_seats: int, preferences: Optional[Dict[str, Any]] = None) -> Ride:
        if available_seats < 1:
            raise ValueError("Available seats must be at least 1")

        # Validate GPS coordinates
        if not self.gps_service.validate_coordinates(origin) or not self.gps_service.validate_coordinates(destination):
            raise ValueError("Invalid origin or destination coordinates")

        # Optimize route for the ride
        optimized_route = self.route_optimizer.optimize_route(origin, destination)

        new_ride = Ride(
            driver_id=driver_id,
            origin_lat=origin['lat'],
            origin_lng=origin['lng'],
            destination_lat=destination['lat'],
            destination_lng=destination['lng'],
            departure_time=departure_time,
            available_seats=available_seats,
            preferences=preferences or {},
            route=optimized_route,
            status='scheduled',
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow()
        )
        try:
            db.session.add(new_ride)
            db.session.commit()
            logger.info(f"Ride created successfully by user {driver_id}, ride_id={new_ride.id}")
            return new_ride
        except SQLAlchemyError as e:
            db.session.rollback()
            logger.error(f"Database error during ride creation by user {driver_id}: {e}")
            raise

    def search_rides(self, origin: Optional[Dict[str, float]] = None, destination: Optional[Dict[str, float]] = None,
                     earliest_departure: Optional[datetime] = None, latest_departure: Optional[datetime] = None,
                     seats_required: int = 1, preferences: Optional[Dict[str, Any]] = None,
                     page: int = 1, per_page: int = 20) -> Dict[str, Any]:
        query = Ride.query.filter(Ride.status == 'scheduled')

        if earliest_departure:
            query = query.filter(Ride.departure_time >= earliest_departure)
        if latest_departure:
            query = query.filter(Ride.departure_time <= latest_departure)

        if seats_required > 0:
            query = query.filter(Ride.available_seats >= seats_required)

        # Filter by preferences if provided
        if preferences:
            for key, value in preferences.items():
                query = query.filter(Ride.preferences[key].astext == str(value))

        # Filter by proximity if origin/destination provided
        if origin:
            origin_lat, origin_lng = origin.get('lat'), origin.get('lng')
            if origin_lat is not None and origin_lng is not None:
                # Simple bounding box filter for performance; can be replaced with geospatial queries
                lat_range = 0.05  # ~5km radius
                lng_range = 0.05
                query = query.filter(
                    and_(
                        Ride.origin_lat.between(origin_lat - lat_range, origin_lat + lat_range),
                        Ride.origin_lng.between(origin_lng - lng_range, origin_lng + lng_range)
                    )
                )
        if destination:
            dest_lat, dest_lng = destination.get('lat'), destination.get('lng')
            if dest_lat is not None and dest_lng is not None:
                lat_range = 0.05
                lng_range = 0.05
                query = query.filter(
                    and_(
                        Ride.destination_lat.between(dest_lat - lat_range, dest_lat + lat_range),
                        Ride.destination_lng.between(dest_lng - lng_range, dest_lng + lng_range)
                    )
                )

        rides_pagination = query.order_by(Ride.departure_time.asc()).paginate(page=page, per_page=per_page, error_out=False)

        rides_list = []
        for ride in rides_pagination.items:
            rides_list.append({
                'id': ride.id,
                'driver_id': ride.driver_id,
                'origin': {'lat': ride.origin_lat, 'lng': ride.origin_lng},
                'destination': {'lat': ride.destination_lat, 'lng': ride.destination_lng},
                'departure_time': ride.departure_time.isoformat(),
                'available_seats': ride.available_seats,
                'preferences': ride.preferences,
                'status': ride.status,
                'route': ride.route,
            })

        return {
            'rides': rides_list,
            'total': rides_pagination.total,
            'page': rides_pagination.page,
            'pages': rides_pagination.pages,
            'per_page': rides_pagination.per_page,
        }

    def join_ride(self, ride_id: int, user_id: int) -> RideParticipant:
        ride = Ride.query.get(ride_id)
        if not ride:
            raise ValueError("Ride not found")
        if ride.status != 'scheduled':
            raise ValueError("Cannot join a ride that is not scheduled")
        if ride.available_seats < 1:
            raise ValueError("No available seats in this ride")

        existing_participant = RideParticipant.query.filter_by(ride_id=ride_id, user_id=user_id).first()
        if existing_participant:
            raise ValueError("User already joined this ride")

        participant = RideParticipant(
            ride_id=ride_id,
            user_id=user_id,
            joined_at=datetime.utcnow(),
            status='pending'  # Could be 'pending', 'confirmed', 'cancelled'
        )
        try:
            ride.available_seats -= 1
            db.session.add(participant)
            db.session.commit()
            logger.info(f"User {user_id} joined ride {ride_id}")
            return participant
        except SQLAlchemyError as e:
            db.session.rollback()
            logger.error(f"Database error during user {user_id} joining ride {ride_id}: {e}")
            raise

    def update_ride_status(self, ride_id: int, status: str) -> Ride:
        ride = Ride.query.get(ride_id)
        if not ride:
            raise ValueError("Ride not found")
        if status not in ['scheduled', 'ongoing', 'completed', 'cancelled']:
            raise ValueError("Invalid ride status")

        ride.status = status
        ride.updated_at = datetime.utcnow()
        try:
            db.session.commit()
            logger.info(f"Ride {ride_id} status updated to {status}")
            return ride
        except SQLAlchemyError as e:
            db.session.rollback()
            logger.error(f"Database error updating ride {ride_id} status: {e}")
            raise

    def get_real_time_tracking(self, ride_id: int) -> Dict[str, Any]:
        ride = Ride.query.get(ride_id)
        if not ride:
            raise ValueError("Ride not found")

        # Fetch latest GPS data for driver and participants
        driver_gps = self.gps_service.get_latest_location(ride.driver_id)
        participants = RideParticipant.query.filter_by(ride_id=ride_id, status='confirmed').all()
        participants_gps = []
        for p in participants:
            gps_data = self.gps_service.get_latest_location(p.user_id)
            if gps_data:
                participants_gps.append({
                    'user_id': p.user_id,
                    'location': {'lat': gps_data.lat, 'lng': gps_data.lng},
                    'timestamp': gps_data.timestamp.isoformat()
                })

        tracking_data = {
            'ride_id': ride_id,
            'driver': {
                'user_id': ride.driver_id,
                'location': {'lat': driver_gps.lat, 'lng': driver_gps.lng} if driver_gps else None,
                'timestamp': driver_gps.timestamp.isoformat() if driver_gps else None
            },
            'participants': participants_gps,
            'route': ride.route,
            'status': ride.status,
            'last_updated': ride.updated_at.isoformat()
        }
        return tracking_data


ride_service = RideService()


@rides_bp.route('/create', methods=['POST'])
@jwt_required()
def create_ride():
    user_id = get_jwt_identity()
    user = get_user_by_id(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    data = request.get_json()
    if not data:
        return jsonify({'error': 'Missing JSON body'}), 400

    try:
        origin = data['origin']
        destination = data['destination']
        departure_time_str = data['departure_time']
        available_seats = int(data['available_seats'])
        preferences = data.get('preferences', {})

        departure_time = datetime.fromisoformat(departure_time_str)
        if departure_time < datetime.utcnow():
            return jsonify({'error': 'Departure time must be in the future'}), 400

        ride = ride_service.create_ride(
            driver_id=user_id,
            origin=origin,
            destination=destination,
            departure_time=departure_time,
            available_seats=available_seats,
            preferences=preferences
        )
        return jsonify({'ride_id': ride.id}), 201
    except (KeyError, ValueError) as e:
        logger.warning(f"Invalid ride creation request by user {user_id}: {e}")
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Unexpected error during ride creation by user {user_id}: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@rides_bp.route('/search', methods=['GET'])
@jwt_required()
def search_rides():
    try:
        origin_lat = request.args.get('origin_lat', type=float)
        origin_lng = request.args.get('origin_lng', type=float)
        destination_lat = request.args.get('destination_lat', type=float)
        destination_lng = request.args.get('destination_lng', type=float)
        earliest_departure_str = request.args.get('earliest_departure')
        latest_departure_str = request.args.get('latest_departure')
        seats_required = request.args.get('seats_required', default=1, type=int)
        page = request.args.get('page', default=1, type=int)
        per_page = request.args.get('per_page', default=20, type=int)

        preferences = {}
        # Extract preferences from query params prefixed with 'pref_'
        for key, value in request.args.items():
            if key.startswith('pref_'):
                pref_key = key[5:]
                preferences[pref_key] = value

        origin = {'lat': origin_lat, 'lng': origin_lng} if origin_lat is not None and origin_lng is not None else None
        destination = {'lat': destination_lat, 'lng': destination_lng} if destination_lat is not None and destination_lng is not None else None

        earliest_departure = datetime.fromisoformat(earliest_departure_str) if earliest_departure_str else None
        latest_departure = datetime.fromisoformat(latest_departure_str) if latest_departure_str else None

        results = ride_service.search_rides(
            origin=origin,
            destination=destination,
            earliest_departure=earliest_departure,
            latest_departure=latest_departure,
            seats_required=seats_required,
            preferences=preferences if preferences else None,
            page=page,
            per_page=per_page
        )
        return jsonify(results), 200
    except ValueError as e:
        logger.warning(f"Invalid ride search parameters: {e}")
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Unexpected error during ride search: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@rides_bp.route('/<int:ride_id>/join', methods=['POST'])
@jwt_required()
def join_ride(ride_id: int):
    user_id = get_jwt_identity()
    user = get_user_by_id(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    try:
        participant = ride_service.join_ride(ride_id=ride_id, user_id=user_id)
        return jsonify({'participant_id': participant.id, 'status': participant.status}), 200
    except ValueError as e:
        logger.warning(f"User {user_id} failed to join ride {ride_id}: {e}")
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Unexpected error during user {user_id} joining ride {ride_id}: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@rides_bp.route('/<int:ride_id>/status', methods=['PATCH'])
@jwt_required()
def update_ride_status(ride_id: int):
    user_id = get_jwt_identity()
    user = get_user_by_id(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    data = request.get_json()
    if not data or 'status' not in data:
        return jsonify({'error': 'Missing status field in request body'}), 400

    new_status = data['status']
    try:
        ride = Ride.query.get(ride_id)
        if not ride:
            return jsonify({'error': 'Ride not found'}), 404
        if ride.driver_id != user_id:
            return jsonify({'error': 'Only the driver can update ride status'}), 403

        updated_ride = ride_service.update_ride_status(ride_id=ride_id, status=new_status)
        return jsonify({'ride_id': updated_ride.id, 'status': updated_ride.status}), 200
    except ValueError as e:
        logger.warning(f"Invalid status update for ride {ride_id} by user {user_id}: {e}")
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Unexpected error updating ride {ride_id} status by user {user_id}: {e}")
        return jsonify({'error': 'Internal server error'}), 500


@rides_bp.route('/<int:ride_id>/tracking', methods=['GET'])
@jwt_required()
def get_real_time_tracking(ride_id: int):
    user_id = get_jwt_identity()
    user = get_user_by_id(user_id)
    if not user:
        return jsonify({'error': 'User not found'}), 404

    try:
        tracking_data = ride_service.get_real_time_tracking(ride_id=ride_id)
        # Authorization: Only driver or participants can access tracking
        if user_id != tracking_data['driver']['user_id'] and user_id not in [p['user_id'] for p in tracking_data['participants']]:
            return jsonify({'error': 'Unauthorized to access tracking data'}), 403

        return jsonify(tracking_data), 200
    except ValueError as e:
        logger.warning(f"Tracking request for invalid ride {ride_id} by user {user_id}: {e}")
        return jsonify({'error': str(e)}), 404
    except Exception as e:
        logger.error(f"Unexpected error fetching tracking data for ride {ride_id} by user {user_id}: {e}")
        return jsonify({'error': 'Internal server error'}), 500